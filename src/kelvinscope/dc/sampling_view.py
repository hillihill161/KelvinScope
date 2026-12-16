"""只导出绘图所需的板形、取样轨迹、端口和来源。"""

import shapely as sh


def trace(board, probe, shunt):
    """仅高亮从输入焊盘连续到达目标焊盘的同层无分支中心线。"""
    parts = [
        p
        for p in board["primitives"]
        if p["layer"] == probe.spec["layer"] and p["net"] == probe.spec["net"]
    ]
    lines = [
        p
        for p in parts
        if p["type"] in ("LINE", "ARC") and p.get("centerline") is not None
    ]
    pad = (
        next(
            p["geometry"]
            for p in parts
            if p["id"] == shunt.spec["id"] and p["type"] == "PAD"
        )
        if shunt.spec["layer"] == probe.spec["layer"]
        else None
    )
    if pad is None or not lines:
        return {"reason": "未发现直达同层线，按实体连通区求解"}
    merged = sh.line_merge(sh.MultiLineString([p["centerline"] for p in lines]))
    paths = [
        g
        for g in sh.get_parts(merged)
        if g.intersects(probe.geometry) and g.intersects(pad)
    ]
    if len(paths) != 1:
        return {"reason": "无唯一同层中心线，按实体连通区求解"}
    path = paths[0]
    if sh.Point(path.coords[0]).distance(probe.geometry) > sh.Point(
        path.coords[-1]
    ).distance(probe.geometry):
        path = path.reverse()

    def entry(geometry):
        hits = sh.get_coordinates(path.intersection(geometry))
        if not len(hits):
            return None
        return list(min(hits, key=lambda p: path.project(sh.Point(p))))

    return {
        "layer": probe.spec["layer"],
        "net": probe.spec["net"],
        "line_mm": list(path.coords),
        "pad_entry_mm": entry(pad),
        "pour_entry_mm": entry(
            sh.union_all(
                [p["geometry"] for p in parts if p["type"] in ("POURED", "FILL")]
            )
        ),
        "tracks": [
            {
                "id": p["id"],
                "source": p["source"],
                "width_mm": p["raw"].get("width", 0) * 0.0254,
            }
            for p in lines
            if p["centerline"].intersection(path).length > 0
        ],
    }


def overview(board, m):
    routes = []
    for index, c in enumerate(m.channels):
        ends = c["shunt"][:: c["polarity"]]
        routes.append(
            [
                trace(board, m.probes[index, side], m.electrodes[endpoint])
                for side, endpoint in zip((1, -1), ends)
            ]
        )

    def subset(obj, names):
        return {k: obj.get(k) for k in names.split()}

    return {
        "outline": board["outline"],
        "bounds": board["outline"].bounds,
        "routes": routes,
        "islands": [
            subset(i, "id net layer region geometry") for i in board["islands"]
        ],
        "pads": [
            subset(p, "id ref num center_mm net layers islands mapping source")
            for p in board["pads"]
        ],
        "vias": [
            subset(p, "id net center_mm layers hole_mm diameter_mm source")
            for p in board["vias"]
        ],
        "components": [
            subset(
                c,
                "ref part value footprint center_mm layer source sheet resistance_ohm",
            )
            for c in board["components"]
        ],
        "lands": [
            subset(p, "id layer geometry")
            for p in board["primitives"]
            if p["type"] == "PAD"
        ],
        "links": [
            l
            for l in board["links"]
            if any(l["net"] == c.get("output", {}).get("net") for c in m.channels)
        ],
    }
