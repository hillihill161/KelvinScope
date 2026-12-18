"""面接触和共享边可导通；点接触、同名异层和孔内重叠均不能直接导通。"""

from collections import defaultdict

from shapely import STRtree, MultiPolygon, box, prepare, set_precision, union_all
from shapely.ops import nearest_points

from .geometry import GRID
from .parser import issue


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


def cut_index(board):
    """同一组钻孔只合并一次。先按原精度合并相交的孔，再索引不相交的面。"""
    cache = {}
    result = {}
    for layer in board["stack"]:
        indices = tuple(
            i for i, cut in enumerate(board["cuts"]) if layer in cut["layers"]
        )
        if indices not in cache:
            holes = set_precision(
                union_all([board["cuts"][i]["geometry"] for i in indices]), GRID
            )
            cache[indices] = STRtree(list(surfaces(holes)))
        result[layer] = cache[indices]
    return result


def subtract_cuts(g, tree):
    if g.is_empty or not len(tree):
        return g
    x, y, u, v = g.bounds
    indices = tree.query(box(x - GRID, y - GRID, u + GRID, v + GRID))
    if not len(indices):
        return g
    parts = tree.geometries.take(sorted(indices))
    holes = (
        parts[0]
        if len(parts) == 1
        else set_precision(MultiPolygon(parts), GRID, mode="pointwise")
    )
    return g.difference(holes)


def connect(board):
    log = board["diagnostics"]
    named = board["declared_nets"]
    plated = [p for p in board["pads"] + board["vias"] if p["plated"]]
    drills = STRtree([p["drill"] for p in plated])
    groups = defaultdict(list)
    holes = cut_index(board)
    outline = board["outline"]
    if outline is not None:
        outline = set_precision(outline, GRID)
    for part in board["primitives"]:
        if part["role"] != "copper":
            continue
        layer = part["layer"]
        net = part["net"]
        g = set_precision(part["geometry"], GRID)
        if outline is not None:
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
    islands = []
    by_id = defaultdict(list)
    by_net = defaultdict(list)
    touch = defaultdict(list)
    for (layer, net), records in groups.items():
        items, geoms = zip(*records)
        tree = STRtree(geoms)
        if net and net not in named:
            issue(
                log,
                "IMPLICIT_NET",
                f"网络 {net} 未显式声明",
                items[0]["source"],
                "warning",
                net=net,
            )
        metal = union_all(geoms, grid_size=GRID)
        for poly in sorted(surfaces(metal), key=lambda g: (-g.area, g.bounds)):
            i = len(islands)
            prepare(poly)
            members = sorted(
                j
                for j in tree.query(poly, predicate="intersects")
                # 面内点严格在岛内可证明面积交叠。多面、边界及退化情形仍按面积判定。
                if poly.contains_properly(geoms[j].representative_point())
                or poly.intersection(geoms[j]).area > 0
            )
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
        for j, part in enumerate(items):
            if part["type"] != "PAD":
                continue
            for k in sorted(tree.query(geoms[j], predicate="intersects")):
                if j != k and contact(geoms[j], geoms[k]):
                    touch[part["id"]].append(
                        {"layer": layer, "id": items[k]["id"], "type": items[k]["type"]}
                    )
    # 异网接触是诊断，不改变两个网的逻辑归属。
    tree = STRtree([x["geometry"] for x in islands])
    for a in islands:
        ga = a["geometry"]
        for j in tree.query(ga, predicate="intersects"):
            b = islands[j]
            if j <= a["id"] or a["layer"] != b["layer"] or a["net"] == b["net"]:
                continue
            overlap = ga.intersection(b["geometry"])
            if overlap.is_empty:
                continue
            issue(
                log,
                "NET_CONTACT",
                f"异网接触 {a['net']} / {b['net']}",
                board["source"],
                layer=a["layer"],
                nets=[a["net"], b["net"]],
                xy_mm=list(overlap.representative_point().coords[0]),
                islands=[a["id"], int(j)],
            )
    parent = list(range(len(islands)))

    def find(i):
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    links = []
    for p in board["pads"] + board["vias"]:
        ids = p["islands"] = by_id[p["id"]]
        if "num" in p:
            p["contacts"] = touch[p["id"]]
        if p.get("drill_only"):
            rim = set_precision(p["drill"], GRID).boundary
            for i in tree.query(rim, predicate="intersects"):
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
            candidates.extend(
                int(i) for i in tree.query(boundary) if islands[i]["layer"] in hidden
            )
        taps = {}
        for i in candidates:
            island = islands[i]
            layer = island["layer"]
            surface = island["geometry"]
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
    for island in islands:
        island["region"] = find(island["id"])
    board.update(islands=islands, links=links, nets=[])
    for net in sorted((set(named) | set(by_net)) - {""}):
        ids = by_net[net]
        regions = sorted({find(i) for i in ids})
        pads = [p for p in board["pads"] if p["net"] == net]
        terminals = sorted({find(i) for p in pads for i in p["islands"]})
        if len(terminals) > 1:
            left_ids = [i for i in ids if find(i) == terminals[0]]
            right_ids = [i for i in ids if find(i) in terminals[1:]]
            # 在两个区域间取最近边界，优先在同一层给出可定位的缺口。
            right_tree = STRtree([islands[j]["geometry"] for j in right_ids])
            choices = []
            for i in left_ids:
                a = islands[i]
                same = [j for j in right_ids if islands[j]["layer"] == a["layer"]]
                j = (
                    min(
                        same,
                        key=lambda j: a["geometry"].distance(islands[j]["geometry"]),
                    )
                    if same
                    else right_ids[right_tree.nearest(a["geometry"])]
                )
                choices.append((a, islands[j]))
            a, b = min(
                choices,
                key=lambda pair: (
                    pair[0]["layer"] != pair[1]["layer"],
                    pair[0]["geometry"].distance(pair[1]["geometry"]),
                ),
            )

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
    return board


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
