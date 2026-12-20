"""面接触和共享边可导通；点接触、同名异层和孔内重叠均不能直接导通。"""

import time
from collections import defaultdict

from shapely import (
    GEOSException,
    MultiPolygon,
    Polygon,
    STRtree,
    box,
    destroy_prepared,
    get_precision,
    prepare,
    set_precision,
    snap,
    union_all,
)
from shapely import bounds as geom_bounds
from shapely.ops import nearest_points

from .geometry import GRID
from .parser import issue

PHASES = (
    "C1_cut_index",
    "C2_clip_drill",
    "C3_union_islands",
    "C4_net_contact",
    "C5_barrel_uf",
    "C6_open_gap",
)
_CLUSTER_MARGIN = 2 * GRID


def surfaces(g):
    if g.is_empty:
        return
    if g.geom_type == "Polygon":
        yield g
    elif hasattr(g, "geoms"):
        for part in g.geoms:
            yield from surfaces(part)


def contact(a, b):
    overlap = a.intersection(b)
    return overlap.area > 0 or overlap.length > 0


def _cluster_components(geoms, margin, tree=None):
    """按扩展包围盒求连通分量；不同分量间距严格大于 margin，并集互不影响。"""
    n = len(geoms)
    if n <= 1:
        return ([[0]] if n == 1 else []), tree
    if tree is None:
        tree = STRtree(geoms)
    b = geom_bounds(geoms)
    boxes = box(b[:, 0] - margin, b[:, 1] - margin, b[:, 2] + margin, b[:, 3] + margin)
    visited = bytearray(n)
    clusters = []
    for start in range(n):
        if visited[start]:
            continue
        visited[start] = 1
        comp = [start]
        head = 0
        while head < len(comp):
            u = comp[head]
            head += 1
            for v in tree.query(boxes[u]):
                vi = int(v)
                if not visited[vi]:
                    visited[vi] = 1
                    comp.append(vi)
        if len(comp) > 1:
            comp.sort()
        clusters.append(comp)
    del boxes, b
    return clusters, tree


def _normalize_single(g, grid_size):
    if grid_size:
        if get_precision(g) != grid_size:
            g = set_precision(g, grid_size)
        if g.geom_type != "Polygon" and not g.is_empty:
            g = union_all([g], grid_size=grid_size)
    return g


def clustered_union(geoms, *, grid_size=GRID, margin=None):
    """按包围盒连通分量无损分簇并集，跳过孤立单图元的全局 union_all。"""
    non_empty = [g for g in geoms if not g.is_empty]
    if not non_empty:
        return Polygon()
    pad = (
        (2 * grid_size if grid_size else _CLUSTER_MARGIN) if margin is None else margin
    )
    clusters, _ = _cluster_components(non_empty, pad)
    parts = []
    for comp in clusters:
        if len(comp) == 1:
            part = _normalize_single(non_empty[comp[0]], grid_size)
        else:
            part = union_all([non_empty[k] for k in comp], grid_size=grid_size)
        parts.extend(surfaces(part))
    if not parts:
        return Polygon()
    return parts[0] if len(parts) == 1 else MultiPolygon(parts)


def cut_index(board):
    """同一组钻孔只合并一次。先按包围盒分簇合并相交的孔，再索引不相交的面。"""
    cache = {}
    result = {}
    for layer in board["stack"]:
        indices = tuple(
            i for i, cut in enumerate(board["cuts"]) if layer in cut["layers"]
        )
        if indices not in cache:
            raw = [
                board["cuts"][i]["geometry"]
                for i in indices
                if not board["cuts"][i]["geometry"].is_empty
            ]
            polys = []
            if raw:
                clusters, _ = _cluster_components(raw, _CLUSTER_MARGIN)
                for comp in clusters:
                    part = (
                        raw[comp[0]]
                        if len(comp) == 1
                        else union_all([raw[k] for k in comp])
                    )
                    polys.extend(surfaces(set_precision(part, GRID)))
            cache[indices] = STRtree(polys)
        result[layer] = cache[indices]
    return result


def subtract_cuts(g, tree):
    if g.is_empty or not len(tree):
        return g
    # 距离阈值取 2*GRID，覆盖重合、相切及 GRID 网格吸附边界，避免遗漏钻孔扣减。
    indices = tree.query(g, predicate="dwithin", distance=_CLUSTER_MARGIN)
    if not len(indices):
        return g
    parts = tree.geometries.take(sorted(indices))
    holes = (
        parts[0]
        if len(parts) == 1
        else set_precision(MultiPolygon(parts), GRID, mode="pointwise")
    )
    return g.difference(holes)


def _open_gap_pair(islands, left_ids, right_ids):
    """在两个导电区间查找最近缺口岛对；优先同层，等距时按最小岛 ID 确定性收敛。"""
    right_by_layer = defaultdict(list)
    for j in right_ids:
        right_by_layer[islands[j]["layer"]].append(j)
    right_trees = {
        layer: STRtree([islands[j]["geometry"] for j in lids])
        for layer, lids in right_by_layer.items()
    }
    has_same_layer = any(islands[i]["layer"] in right_trees for i in left_ids)
    best = None
    if has_same_layer:
        for i in left_ids:
            a = islands[i]
            layer = a["layer"]
            rtree = right_trees.get(layer)
            if rtree is None:
                continue
            idxs, dists = rtree.query_nearest(
                a["geometry"], all_matches=True, return_distance=True
            )
            j = right_by_layer[layer][int(min(idxs))]
            dist = float(dists[0])
            if best is None or dist < best[0]:
                best = (dist, a, islands[j])
    else:
        right_tree = STRtree([islands[j]["geometry"] for j in right_ids])
        for i in left_ids:
            a = islands[i]
            idxs, dists = right_tree.query_nearest(
                a["geometry"], all_matches=True, return_distance=True
            )
            j = right_ids[int(min(idxs))]
            dist = float(dists[0])
            if best is None or dist < best[0]:
                best = (dist, a, islands[j])
        del right_tree
    del right_trees, right_by_layer
    return best[1], best[2]


def connect(board, *, on_phase=None):
    def emit(event, phase, seconds=None, detail=None):
        if on_phase is not None:
            on_phase(event, phase, seconds, detail)

    log = board["diagnostics"]
    named = board["declared_nets"]

    # C1: 钻孔合并与空间索引
    emit("start", "C1_cut_index")
    t0 = time.monotonic()
    plated = [p for p in board["pads"] + board["vias"] if p["plated"]]
    drills = STRtree([p["drill"] for p in plated])
    holes = cut_index(board)
    emit(
        "end",
        "C1_cut_index",
        round(time.monotonic() - t0, 5),
        {"plated": len(plated), "hole_layers": len(holes)},
    )

    # C2: 裁板框与扣孔
    emit("start", "C2_clip_drill")
    t0 = time.monotonic()
    groups = defaultdict(list)
    outline = board["outline"]
    outline_prepared = False
    outline_empty = False
    if outline is not None:
        outline = set_precision(outline, GRID)
        outline_empty = outline.is_empty
        if not outline_empty:
            prepare(outline)
            outline_prepared = True
            ox0, oy0, ox1, oy1 = outline.bounds
    copper_prims = 0
    try:
        for part in board["primitives"]:
            if part["role"] != "copper":
                continue
            copper_prims += 1
            layer = part["layer"]
            net = part["net"]
            g = set_precision(part["geometry"], GRID)
            if outline is not None and not g.is_empty:
                if outline_empty:
                    g = Polygon()
                else:
                    x0, y0, x1, y1 = g.bounds
                    if (
                        x1 < ox0 - _CLUSTER_MARGIN
                        or x0 > ox1 + _CLUSTER_MARGIN
                        or y1 < oy0 - _CLUSTER_MARGIN
                        or y0 > oy1 + _CLUSTER_MARGIN
                    ):
                        g = Polygon()
                    else:
                        env = box(
                            x0 - _CLUSTER_MARGIN,
                            y0 - _CLUSTER_MARGIN,
                            x1 + _CLUSTER_MARGIN,
                            y1 + _CLUSTER_MARGIN,
                        )
                        if g.geom_type in (
                            "Polygon",
                            "MultiPolygon",
                        ) and outline.contains_properly(env):
                            pass
                        elif outline.disjoint(env):
                            g = Polygon()
                        else:
                            g = g.intersection(outline)
            g = subtract_cuts(g, holes[layer])
            if not g.area:
                if part["type"] == "LINE" and net:
                    matches = [
                        plated[i]
                        for i in drills.query(part["geometry"], predicate="covered_by")
                        if plated[i]["net"] == net and layer in plated[i]["layers"]
                    ]
                    if len(matches) == 1:
                        issue(
                            log,
                            "DRILLED_TRACK",
                            "短线全部位于同网镀孔内，钻后不留铜",
                            part["source"],
                            "info",
                            net=net,
                            layer=layer,
                            hole=matches[0]["id"],
                        )
                        continue
                issue(
                    log,
                    "NO_METAL",
                    "裁剪或钻孔后无铜面",
                    part["source"],
                    net=net,
                    layer=layer,
                )
                continue
            groups[layer, net].append((part, g))
    finally:
        if outline_prepared:
            destroy_prepared(outline)
    del holes, drills, plated, outline
    emit(
        "end",
        "C2_clip_drill",
        round(time.monotonic() - t0, 5),
        {"copper_prims": copper_prims, "layer_net_groups": len(groups)},
    )

    # C3: 分簇并集、铜岛成员归属与焊盘接触
    emit("start", "C3_union_islands")
    t0 = time.monotonic()
    islands = []
    by_id = defaultdict(list)
    by_net = defaultdict(list)
    touch = defaultdict(list)
    for key in list(groups):
        layer, net = key
        records = groups.pop(key)
        items, geoms = zip(*records)
        if net and net not in named:
            issue(
                log,
                "IMPLICIT_NET",
                f"网络 {net} 未显式声明",
                items[0]["source"],
                "warning",
                net=net,
            )
        if len(geoms) == 1:
            clusters = [[0]]
            tree = None
        else:
            clusters, tree = _cluster_components(geoms, _CLUSTER_MARGIN)
        polys_with_cluster = []
        multi_indices = set()
        for comp in clusters:
            if len(comp) == 1:
                part_geom = _normalize_single(geoms[comp[0]], GRID)
                for poly in surfaces(part_geom):
                    polys_with_cluster.append((poly, comp))
            else:
                multi_indices.update(comp)
                merged = union_all([geoms[k] for k in comp], grid_size=GRID)
                for poly in surfaces(merged):
                    polys_with_cluster.append((poly, comp))
        polys_with_cluster.sort(key=lambda pair: (-pair[0].area, pair[0].bounds))
        for poly, comp in polys_with_cluster:
            i = len(islands)
            if len(comp) == 1:
                members = comp
            else:
                prepare(poly)
                try:
                    members = sorted(
                        int(j)
                        for j in tree.query(poly, predicate="intersects")
                        # 面内点严格在岛内可证明面积交叠。多面、边界及退化情形仍按面积判定。
                        if poly.contains_properly(geoms[int(j)].representative_point())
                        or poly.intersection(geoms[int(j)]).area > 0
                    )
                finally:
                    destroy_prepared(poly)
            ids = [items[j]["id"] for j in members]
            island = {
                "id": i,
                "layer": layer,
                "net": net,
                "geometry": poly,
                "area_mm2": poly.area,
                "holes": len(poly.interiors),
                "members": ids,
            }
            islands.append(island)
            by_net[net].append(i)
            for uid in ids:
                by_id[uid].append(i)
        if tree is not None and multi_indices:
            for j, part in enumerate(items):
                if part["type"] != "PAD" or j not in multi_indices:
                    continue
                for k in sorted(tree.query(geoms[j], predicate="intersects")):
                    ki = int(k)
                    if j != ki and contact(geoms[j], geoms[ki]):
                        touch[part["id"]].append(
                            {
                                "layer": layer,
                                "id": items[ki]["id"],
                                "type": items[ki]["type"],
                            }
                        )
        del records, items, geoms, clusters, polys_with_cluster, multi_indices, tree
    del groups
    emit(
        "end",
        "C3_union_islands",
        round(time.monotonic() - t0, 5),
        {"islands": len(islands)},
    )

    # C4: 按铜层构建 STRtree 做异网接触检测，不改变逻辑归属。
    emit("start", "C4_net_contact")
    t0 = time.monotonic()
    by_layer = defaultdict(list)
    for island in islands:
        by_layer[island["layer"]].append(island["id"])
    layer_order = list(board["stack"]) + [
        layer for layer in by_layer if layer not in board["stack"]
    ]
    shorts = 0
    for layer in layer_order:
        lids = by_layer.get(layer)
        if not lids or len(lids) < 2:
            continue
        ltree = STRtree([islands[i]["geometry"] for i in lids])
        for pos, aid in enumerate(lids):
            a = islands[aid]
            ga = a["geometry"]
            anet = a["net"]
            for k in sorted(ltree.query(ga)):
                ki = int(k)
                if ki <= pos:
                    continue
                bid = lids[ki]
                b = islands[bid]
                if anet == b["net"]:
                    continue
                if not ga.intersects(b["geometry"]):
                    continue
                overlap = ga.intersection(b["geometry"])
                if overlap.is_empty:
                    continue
                shorts += 1
                issue(
                    log,
                    "NET_CONTACT",
                    f"异网接触 {a['net']} / {b['net']}",
                    board["source"],
                    layer=layer,
                    nets=[a["net"], b["net"]],
                    xy_mm=list(overlap.representative_point().coords[0]),
                    islands=[aid, bid],
                )
        del ltree
    emit(
        "end",
        "C4_net_contact",
        round(time.monotonic() - t0, 5),
        {"shorts": shorts},
    )

    # C5: 跨层孔壁接触与并查集
    emit("start", "C5_barrel_uf")
    t0 = time.monotonic()
    parent = list(range(len(islands)))

    def find(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    layer_trees = {}

    def get_layer_tree(layer):
        ltree = layer_trees.get(layer)
        if ltree is None:
            lids = by_layer.get(layer, [])
            ltree = STRtree([islands[i]["geometry"] for i in lids]) if lids else None
            layer_trees[layer] = ltree
        return ltree

    links = []
    hit_counts = defaultdict(int)
    prepared_c5 = []
    try:
        for p in board["pads"] + board["vias"]:
            ids = p["islands"] = by_id[p["id"]]
            if "num" in p:
                p["contacts"] = touch[p["id"]]
            if p.get("drill_only"):
                rim = set_precision(p["drill"], GRID).boundary
                for layer in layer_order:
                    lids = by_layer.get(layer)
                    if not lids:
                        continue
                    ltree = get_layer_tree(layer)
                    for k in sorted(ltree.query(rim)):
                        i = lids[int(k)]
                        if islands[i]["geometry"].intersects(rim):
                            issue(
                                log,
                                "NET_CONTACT",
                                "无铜环镀孔与导体相接，需核实孔壁连接",
                                p["source"],
                                layer=islands[i]["layer"],
                                net=islands[i]["net"],
                                islands=[int(i)],
                                xy_mm=p["center_mm"],
                            )
                continue
            if not ids:
                issue(
                    log,
                    "NO_CONTACT",
                    "无实体接触面",
                    p["source"],
                    net=p["net"],
                    xy_mm=p["center_mm"],
                )
            if not p["plated"]:
                continue
            boundary = set_precision(p["drill"], GRID).boundary
            # layers 记录铜环图形。镀通孔在隐藏铜环的内层仍可能与实铜接触。
            # 仅支持 Builder 已确认的全通孔，不能按平面重叠推断跨层连接。
            hidden = set(board["stack"][1:-1]).difference(p["layers"])
            candidates = list(ids)
            if hidden:
                for layer in board["stack"][1:-1]:
                    if layer not in hidden:
                        continue
                    lids = by_layer.get(layer)
                    if not lids:
                        continue
                    ltree = get_layer_tree(layer)
                    candidates.extend(lids[int(k)] for k in ltree.query(boundary))
            taps = {}
            for i in candidates:
                island = islands[i]
                layer = island["layer"]
                surface = island["geometry"]
                hit_counts[i] += 1
                if hit_counts[i] == 4:
                    prepare(surface)
                    prepared_c5.append(surface)
                length = (
                    boundary.length
                    if surface.covers(boundary)
                    else surface.intersection(boundary).length
                )
                if length <= GRID:
                    continue
                context = {
                    "layer": layer,
                    "net": p["net"],
                    "xy_mm": p["center_mm"],
                    "islands": [i],
                    "length_mm": length,
                }
                if island["net"] != p["net"] or (layer in hidden and not p["net"]):
                    issue(
                        log,
                        "NET_CONTACT",
                        "孔壁接触异网或未命名铜面",
                        p["source"],
                        nets=[p["net"], island["net"]],
                        **context,
                    )
                    continue
                if abs(length - boundary.length) > 1e-6:
                    # 铜面与钻孔边界均已按 GRID 量化，走线与孔边相交产生的网格顶点
                    # 可能偏离原始弦线 <= 0.5*GRID，按 GRID 对齐边界后再核对真实接触长度。
                    snapped = snap(boundary, surface, GRID)
                    length = surface.intersection(snapped).length
                    context["length_mm"] = length
                if abs(length - boundary.length) > 1e-6 or layer in taps:
                    issue(
                        log,
                        "BAD_BARREL",
                        "孔壁接触不完整或同层接触不唯一",
                        p["source"],
                        **context,
                    )
                    continue
                taps[layer] = {
                    "island": i,
                    "layer": layer,
                    "length_mm": length,
                    "contact": "direct" if layer in hidden else "annulus",
                }
            if not set(p["layers"]).issubset(taps):
                issue(
                    log,
                    "BAD_BARREL",
                    "金属化孔未接触所有声明的铜环",
                    p["source"],
                    net=p["net"],
                    xy_mm=p["center_mm"],
                )
            contacts = [taps[layer] for layer in board["stack"] if layer in taps]
            linked = [t["island"] for t in contacts]
            if len(linked) > 1:
                links.append(
                    {
                        "id": p["id"],
                        "net": p["net"],
                        "islands": linked,
                        "layers": [islands[i]["layer"] for i in linked],
                        "contacts": contacts,
                    }
                )
                for i in linked[1:]:
                    parent[find(i)] = find(linked[0])
    finally:
        for surface in prepared_c5:
            destroy_prepared(surface)
        prepared_c5.clear()
        layer_trees.clear()
    by_layer.clear()
    by_id.clear()
    touch.clear()
    hit_counts.clear()
    for island in islands:
        island["region"] = find(island["id"])
    board.update(islands=islands, links=links, nets=[])
    emit(
        "end",
        "C5_barrel_uf",
        round(time.monotonic() - t0, 5),
        {"links": len(links)},
    )

    # C6: 同名开路缺口搜索（按层 STRtree 最近邻）
    emit("start", "C6_open_gap")
    t0 = time.monotonic()
    open_nets = 0
    for net in sorted((set(named) | set(by_net)) - {""}):
        ids = by_net[net]
        regions = sorted({find(i) for i in ids})
        pads = [p for p in board["pads"] if p["net"] == net]
        terminals = sorted({find(i) for p in pads for i in p["islands"]})
        if len(terminals) > 1:
            open_nets += 1
            left_ids = [i for i in ids if find(i) == terminals[0]]
            right_ids = [i for i in ids if find(i) in terminals[1:]]
            # 在两个区域间取最近边界，优先在同一层给出可定位的缺口。
            a, b = _open_gap_pair(islands, left_ids, right_ids)

            def terminal(island, pads):
                return next(
                    p
                    for p in pads
                    if any(find(i) == island["region"] for i in p["islands"])
                )

            left, right = terminal(a, pads), terminal(b, pads)
            gap = [
                list(pt.coords[0])
                for pt in nearest_points(a["geometry"], b["geometry"])
            ]
            missing = [
                x["parent"]
                for x in board.get("pour_checks", [])
                if x["net"] == net and not x["accepted"]
            ]
            note = "，覆铜几何不完整，连通性待核" if missing else ""
            issue(
                log,
                "OPEN",
                f"{net} 的焊盘分属 {len(terminals)} 个断开的导电区{note}",
                left["source"],
                net=net,
                missing_pours=missing,
                pads=[left["id"], right["id"]],
                gap_mm=gap,
                layers=[a["layer"], b["layer"]],
                xy_mm=[(x + y) / 2 for x, y in zip(*gap)],
                islands=[a["id"], b["id"]],
            )
        elif len(regions) > 1:
            issue(
                log,
                "ISOLATED",
                f"{net} 含 {len(regions)} 个独立导电区",
                board["source"],
                "warning",
                net=net,
                islands=ids,
            )
        board["nets"].append(
            {
                "name": net,
                "declared": named.get(net),
                "active": bool(ids),
                "islands": ids,
                "regions": regions,
                "pads": [p["id"] for p in pads],
                "area_mm2": sum(islands[i]["area_mm2"] for i in ids),
            }
        )
    emit(
        "end",
        "C6_open_gap",
        round(time.monotonic() - t0, 5),
        {"open_nets": open_nets},
    )
    return board


def review_opens(board, candidates):
    """只在独立内存副本重做 C1–C6。仅返回缺失缓存组对焊盘连通的影响。"""
    if board["outline"] is None or any(
        d["level"] == "error" and d["code"] not in {"OPEN", "BAD_POURED", "NO_POURED"}
        for d in board["diagnostics"]
    ):
        return {}
    rejected = {
        (d["net"], d["layer"], d["parent"]): d["source"]
        for d in board["diagnostics"]
        if d["code"] == "BAD_POURED"
    }
    fills = {}
    for c in board["pour_checks"]:
        uid, net, layer = c["parent"], c["net"], c["layer"]
        if (
            uid in candidates
            and not c["accepted"]
            and c["cache"]
            and rejected.get((net, layer, uid)) == c["cache"]
        ):
            fills[uid] = {
                "id": c["cache"]["id"],
                "type": "POURED",
                "role": "copper",
                "source": c["cache"],
                "geometry": candidates[uid],
                "net": net,
                "layer": layer,
            }
    opens = [
        d
        for d in board["diagnostics"]
        if d["code"] == "OPEN"
        and d["missing_pours"]
        and all(
            uid in fills and fills[uid]["net"] == d["net"] for uid in d["missing_pours"]
        )
    ]
    if not opens:
        return {}
    # C5 回填焊盘、过孔的岛与接触。隔离所有会写入的对象，原板不增加任何铜。
    trial = dict(
        board,
        diagnostics=[],
        pads=[p.copy() for p in board["pads"]],
        vias=[v.copy() for v in board["vias"]],
        primitives=list(board["primitives"]),
    )
    trial["primitives"].extend(fills[uid] for d in opens for uid in d["missing_pours"])
    try:
        connect(trial)
    except (GEOSException, ValueError, ArithmeticError):
        return {}
    if any(d["level"] == "error" and d["code"] != "OPEN" for d in trial["diagnostics"]):
        return {}

    def regions(b, net):
        return {
            b["islands"][i]["region"]
            for p in b["pads"]
            if p["net"] == net
            for i in p["islands"]
        }

    result = {}
    for d in opens:
        net = d["net"]
        before = regions(board, net)
        after = regions(trial, net)
        if len(before) > 1 and len(after) == 1:
            result[net] = {
                "parents": d["missing_pours"],
                "pads": d["pads"],
                "regions": sorted(before),
                "after": len(after),
            }
    return result


def single_layer(board, net, layer, ports):
    """受控模型接口。返回同一物理铜岛，端口为板内焊盘 ID。"""
    if board["blocked"]:
        raise ValueError("存在阻断诊断，无法交付定量几何")
    ports = list(ports)
    if not net or len(set(ports)) < 2:
        raise ValueError("需明确网络和至少两个端口")
    if any(x["net"] == net and x["layer"] != layer for x in board["islands"]):
        raise ValueError("多层网络超出单层范围")
    pads = {x["id"]: x for x in board["pads"] if x["net"] == net}
    if any(x not in pads for x in ports):
        raise ValueError("端口与网络不符")
    common = set.intersection(*(set(pads[x]["islands"]) for x in ports))
    if len(common) != 1:
        raise ValueError("端口断开或归属不唯一")
    return board["islands"][common.pop()]["geometry"]
