"""从已验收的 P1 网格读点。所有搜索均以物理岛为索引。"""

from functools import cached_property
from math import ceil, dist

import numpy as np
import shapely as sh

from ..geometry import GRID
from .instrumentation import to_list
from .model import DCError, pad_contact, scalar
from .sampling import keys
from .sampling_view import trace

DEFAULTS = {
    "mode": "copper",
    "radius_mm": 3.0,
    "step_mm": 0.25,
    "refine": 4,
    "margin_mm": 0.05,
    "width_mm": 0.15,
    "clearance_mm": 0.15,
    "offset_mm": 0.05,
    "escape_mm": 0.35,
    "top": 5,
    "max_move_mm": None,
    "layers": None,
    "allow": [],
    "exclude": [],
    "fixed": {},
    "contacts": {},
    "case_labels": None,
    "min_improvement_ma": 0.0,
    "merge_mm": None,
}


def options(board, cfg, search):
    keys(search, (), DEFAULTS)
    o = DEFAULTS | search
    for k in ("radius_mm", "step_mm", "width_mm", "offset_mm", "escape_mm"):
        scalar(o[k], k)
    for k in ("margin_mm", "clearance_mm", "min_improvement_ma"):
        if scalar(o[k], k, signed=True) < 0:
            raise DCError("CONFIG", k + " 不能为负")
    if o["max_move_mm"] is not None:
        scalar(o["max_move_mm"], "max_move_mm")
    for k in ("refine", "top"):
        if type(o[k]) is not int or not 1 <= o[k] <= 100:
            raise DCError("CONFIG", k + " 应为 1 至 100 的整数")
    if o["merge_mm"] is None:
        o["merge_mm"] = o["step_mm"] / o["refine"]
    scalar(o["merge_mm"], "merge_mm")
    if o["mode"] not in ("pad_edge", "copper", "both"):
        raise DCError("CONFIG", "mode 需为 pad_edge / copper / both")
    if o["layers"] is None:
        o["layers"] = board["stack"]
    if not isinstance(o["layers"], list) or any(
        type(i) is not int or i not in board["stack"] for i in o["layers"]
    ):
        raise DCError("CONFIG", "layers 必须是工程铜层号列表")
    names = [c["name"] for c in cfg["channels"]]
    keys(o["fixed"], (), names)
    for sides in o["fixed"].values():
        if not isinstance(sides, list) or any(
            s not in ("plus", "minus") for s in sides
        ):
            raise DCError("CONFIG", "fixed 指定保留原面积读数的 plus / minus")
    if not isinstance(o["contacts"], dict) or "主接触" in o["contacts"]:
        raise DCError("CONFIG", "contacts 应为具名接触覆盖，主接触为保留名")
    for label, spec in o["contacts"].items():
        keys(spec, (), names)
        if not spec or not label.strip():
            raise DCError("CONFIG", "接触对照不能为空")
        for values in spec.values():
            keys(values, (), ("shunt_in", "shunt_out"))
    if o["case_labels"] is None:
        o["case_labels"] = [f"工况 {i + 1}" for i in range(len(cfg["cases_a"]))]
    labels = o["case_labels"]
    if (
        not isinstance(labels, list)
        or len(labels) != len(cfg["cases_a"])
        or any(not isinstance(x, str) for x in labels)
    ):
        raise DCError("CONFIG", "case_labels 应逐工况给出名称")
    for tag in ("allow", "exclude"):
        if not isinstance(o[tag], list):
            raise DCError("CONFIG", tag + " 应为区域列表")
        for a in o[tag]:
            keys(a, ("polygon_mm",), ("channel", "side", "layer"))
            if (
                "layer" in a
                and (type(a["layer"]) is not int or a["layer"] not in board["stack"])
                or "side" in a
                and a["side"] not in ("plus", "minus")
                or "channel" in a
                and a["channel"] not in names
            ):
                raise DCError("CONFIG", "区域通道、极性或层不符")
            polygon(a)
    return o


def polygon(a):
    points = a["polygon_mm"]
    if (
        not isinstance(points, list)
        or len(points) < 3
        or any(not isinstance(p, list) or len(p) != 2 for p in points)
    ):
        raise DCError("CONFIG", "区域需要至少三个二维点")
    g = sh.Polygon([[scalar(x, "polygon_mm", signed=True) for x in p] for p in points])
    if not g.is_valid or not g.area:
        raise DCError("CONFIG", "区域自交或无面积")
    return g


class Field:
    """只查询原网格三角形，不对散点重新 Delaunay。无覆盖返回 NaN。"""

    def __init__(self, patch, volts):
        self.patch = patch
        self.v = volts[patch.nodes]

    @cached_property
    def index(self):
        t = self.patch.xy[self.patch.tri]
        return sh.STRtree(sh.box(*t.min(axis=1).T, *t.max(axis=1).T))

    def read(self, xy, *, original=False):
        xy = np.asarray(xy, float).reshape(-1, 2)
        out = np.full((len(xy), self.v.shape[1]), np.nan)
        p = self.patch
        allowed = sh.intersects_xy(p.island["geometry"], *xy.T)
        idx, t = self.index.query(sh.points(xy), predicate="dwithin", distance=GRID)
        tri = p.tri[t]
        delta = xy[idx] - p.xy[tri[:, 0]]
        weights = np.einsum("tij,tj->ti", p.grad[t], delta)
        weights[:, 0] += 1
        ok = allowed[idx] & (weights.min(axis=1) >= -1e-9)
        if not original:
            ok &= ~p.ideal[t]
        out[idx[ok]] = np.einsum("ti,tij->tj", weights[ok], self.v[tri[ok]])
        return out


def identify(board, model, row, sign):
    c = model.channels[row]
    e = c["shunt"][0 if sign == c["polarity"] else 1]
    end = model.electrodes[e]
    probe = model.probes[row, sign]
    land = pad_contact(
        board,
        end.spec["net"],
        end.spec["layer"],
        {k: v for k, v in end.spec.items() if k in ("id", "ref")}
        | {"pad": end.spec["num"]},
    )
    route = trace(board, probe, end)
    if not route.get("pad_entry_mm"):
        # 远端试片的取样线可能先到出口电极。仅接受唯一命中。
        other = [
            trace(board, probe, x)
            for x in model.electrodes
            if x.island == probe.island and x.spec["id"] != probe.spec["id"]
        ]
        hits = [r for r in other if r.get("pad_entry_mm")]
        if len(hits) == 1:
            route = hits[0]
    xy = route.get("pad_entry_mm") or probe.spec["center_mm"]
    orig = {
        "xy_mm": xy,
        "layer": probe.spec["layer"],
        "island": probe.island,
        "kind": "中心线入焊盘" if route.get("pad_entry_mm") else "取样焊盘中心参考",
        "probe": probe.spec,
        "route": route,
    }
    return land, orig


def union(gs):
    return sh.set_precision(sh.union_all(list(gs)), 0)


def copper_domain(board, terminal, layers):
    """同一物理区可跨层。孤岛、挖空和异网均不补面。"""
    for i in board["islands"]:
        if (
            i["layer"] not in layers
            or i["net"] != terminal["net"]
            or i["region"] != terminal["region"]
        ):
            continue
        yield i


def domains(board, models, row, sign, land, orig, o, counts):
    c = models[0].channels[row]
    side = "plus" if sign == 1 else "minus"
    start = sh.Point(land.spec["center_mm"])
    terminal = board["islands"][land.island]
    radius = o["radius_mm"]
    window = start.buffer(radius, quad_segs=96)
    if o["max_move_mm"] is not None:
        window = window.intersection(
            sh.Point(orig["xy_mm"]).buffer(o["max_move_mm"], quad_segs=96)
        )
    guard = o["width_mm"] / 2
    setback = guard + o["margin_mm"]
    tracks = {x["id"] for x in orig["route"].get("tracks", [])}
    for i in board["islands"]:
        if not window.intersects(i["geometry"]):
            continue
        if i["layer"] not in o["layers"]:
            counts["未选铜层"] += 1
        elif i["net"] != terminal["net"]:
            counts["其他网络"] += 1
        elif i["region"] != terminal["region"]:
            counts["断开铜岛"] += 1
    for i in copper_domain(board, terminal, o["layers"]):
        uid, layer = i["id"], i["layer"]
        metal = sh.set_precision(i["geometry"], 0)
        if not window.intersects(metal):
            continue

        def matching(tag):
            return [
                a
                for a in o[tag]
                if a.get("channel", c["name"]) == c["name"]
                and a.get("side", side) == side
            ]

        allow = matching("allow")
        scope = window
        if allow:
            scope = scope.intersection(
                union(polygon(a) for a in allow if a.get("layer", layer) == layer)
            )
        clip = window.envelope.buffer(o["escape_mm"] + setback + o["clearance_mm"] + 1)
        parts = [
            p
            for p in board["primitives"]
            if p["layer"] == layer
            and p["role"] == "copper"
            and p["geometry"].intersects(clip)
        ]
        source = [
            p
            for p in parts
            if p["net"] == i["net"] and p["geometry"].intersects(window)
        ]
        avoid = union(
            polygon(a) for a in matching("exclude") if a.get("layer", layer) == layer
        )
        keepout = union(
            p["geometry"]
            for p in board["primitives"]
            if p["role"] == "constraint"
            and p["layer"] in (layer, 12)
            and (
                p["raw"].get("regionType") != "PROHIBIT"
                or not p["raw"].get("prohibitType")
                or "TRACK" in p["raw"]["prohibitType"]
            )
        )
        electrodes = union(
            e.geometry for m in models for e in m.electrodes if e.island == uid
        )
        other = union(
            s["geometry"].intersection(clip)
            for s in board["islands"]
            if s["layer"] == layer and s["id"] != uid and s["geometry"].intersects(clip)
        )
        same = union(
            p["geometry"].intersection(clip)
            for p in parts
            if p["net"] == i["net"] and p["id"] not in tracks
        )
        obstructions = union(
            p["geometry"]
            for p in parts
            if p["type"] in ("PAD", "VIA")
            and p["id"] != land.spec["id"]
            and p["net"] == i["net"]
        )
        # 在岛外的试引线也要避开非镀孔、通槽和其他钻孔。
        holes = union(
            [sh.Polygon(r) for r in metal.interiors]
            + [
                cut["geometry"]
                for cut in board["cuts"]
                if layer in cut["layers"] and cut["geometry"].intersects(clip)
            ]
        )
        blocked = {
            "等电位接触": electrodes.buffer(setback),
            "其他焊盘或过孔": obstructions.buffer(setback),
            "禁止布线": keepout.buffer(guard),
            "用户排除": avoid.buffer(guard),
            "异网或异岛间距": other.buffer(guard + o["clearance_mm"]),
            "孔洞退让": holes.buffer(setback),
        }
        routing = (
            sh.set_precision(board["outline"], 0)
            .buffer(-setback)
            .difference(union(blocked.values()))
        )
        safe = scope.intersection(routing)
        area = (
            metal.buffer(-setback).intersection(safe)
            if o["mode"] != "pad_edge"
            else sh.Polygon()
        )
        edges = []
        if uid == land.island and o["mode"] != "copper":
            # 外缘允许引出，不把铜内退让误套于引出边；短线全长检查禁区与异网。
            # 裁剪焊盘时线路交点会切分同一条直边。共线点不应产生额外的角部退让。
            ring = sh.orient_polygons(
                sh.set_precision(land.geometry, 0).simplify(1e-10)
            ).exterior
            for a, b in zip(ring.coords, list(ring.coords)[1:]):
                length = dist(a, b)
                if length <= 2 * setback:
                    continue
                tangent = (np.array(b) - a) / length
                normal = np.array([tangent[1], -tangent[0]])
                line = sh.LineString([a + tangent * setback, b - tangent * setback])
                edges.append((line, normal, tangent))
        public = {
            "layer": layer,
            "island": uid,
            "net": i["net"],
            "area": area,
            "scope": scope,
            "blocked": {
                k: g.intersection(window)
                for k, g in blocked.items()
                if g.intersects(window)
            },
            "edges": [],
        }
        if allow:
            public["blocked"]["允许范围外"] = window.difference(scope)
        yield {
            "public": public,
            "source": source,
            "edges": edges,
            "safe": safe,
            "area": area,
            "routing": routing,
            "escape": routing.difference(same.buffer(guard)),
        }


def edge_candidate(d, o, line, normal, tangent, xy):
    """Check an arbitrary edge point using the same local escape geometry."""
    delta = o["offset_mm"]
    xy = np.asarray(xy, dtype=float)
    offsets = [xy, xy + tangent * delta, xy - tangent * delta]
    if not d["safe"].covers(sh.LineString(offsets[1:])) or any(
        line.distance(sh.Point(q)) > GRID for q in offsets
    ):
        return None
    reach = o["escape_mm"]
    start = o["width_mm"] / 2 + 1e-5
    if reach <= start:
        raise DCError("CONFIG", "escape_mm 需大于半线宽")
    test = sh.Polygon(
        [offsets[i] + normal * z for z, i in [(start, 1), (start, 2), (reach, 2), (reach, 1)]]
    )
    full = sh.Polygon(
        [offsets[1], offsets[2], offsets[2] + normal * reach, offsets[1] + normal * reach]
    )
    if not d["routing"].covers(full) or not d["escape"].covers(test):
        return None
    return to_list(np.array(offsets)), to_list(xy + normal * reach)


def validate_location(d, o, location):
    """Validate a continuous location without requiring a search-grid hit."""
    xy = np.asarray(location["xy_mm"], dtype=float)
    if location.get("kind") == "铜面":
        area = d["area"]
        if not area.covers(sh.Point(xy).buffer(o["offset_mm"])):
            return None
        delta = o["offset_mm"]
        coords = [xy, xy + [delta, 0], xy - [delta, 0], xy + [0, delta], xy - [0, delta]]
        return to_list(np.asarray(coords)), None
    if location.get("kind") == "焊盘外缘":
        for line, normal, tangent in d["edges"]:
            result = edge_candidate(d, o, line, normal, tangent, xy)
            if result is not None:
                return result
    return None


def generate(d, o, counts, seeds=None):
    """粗网格及优秀点局部加密，在几何和偏移检查后才读电位。"""
    h = o["step_mm"]
    fine = h / o["refine"]
    step = h if seeds is None else fine
    area = d["area"]
    delta = o["offset_mm"]
    if not area.is_empty and area.area:
        x, y, u, v = area.bounds
        if seeds is None:
            if (1 + (u - x) / step) * (1 + (v - y) / step) > 200000:
                raise DCError(
                    "SEARCH_LIMIT", "单岛粗网格超过 20 万点，请缩小范围或增大间距"
                )
            grid = (
                (a, b) for a in np.arange(x, u, step) for b in np.arange(y, v, step)
            )
        else:
            grid = (
                (a + i * step, b + j * step)
                for a, b in seeds
                for i in range(-o["refine"], o["refine"] + 1)
                for j in range(-o["refine"], o["refine"] + 1)
            )
        sh.prepare(area)
        for a, b in grid:
            pos = sh.Point(a, b)
            if not area.covers(pos):
                counts["区域外或退让不足"] += 1
                continue
            if not area.covers(pos.buffer(delta)):
                counts["偏移后离开允许区"] += 1
                continue
            yield (
                [
                    [a, b],
                    [a + delta, b],
                    [a - delta, b],
                    [a, b + delta],
                    [a, b - delta],
                ],
                None,
            )
    for line, normal, tangent in d["edges"]:
        n = max(2, ceil(line.length / step))
        if n > 200000:
            raise DCError("SEARCH_LIMIT", "单边候选过多")
        for pos in sh.line_interpolate_point(line, np.linspace(0, line.length, n + 1)):
            xy = np.array(pos.coords[0])
            if seeds is not None and not any(dist(xy, q) <= h * 1.1 for q in seeds):
                continue
            result = edge_candidate(d, o, line, normal, tangent, xy)
            if result is None:
                counts["局部引出受阻"] += 1
                continue
            d["public"]["edges"].append(sh.LineString(result[0][1:]))
            yield result
