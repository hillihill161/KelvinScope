"""单文件工程副本的实铜、分层铜岛及端点复核。只在本次快照内使用。"""

import base64
import io
import zipfile
import zlib
from hashlib import sha256

import shapely as sh
from gerbonara import GerberFile

from .cam import calibrate, compare, drills, gerber, require
from .geometry import pour, rings
from .proof import source_fills

CAM_ERRORS = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    OSError,
    ArithmeticError,
    AttributeError,
    SyntaxError,
    NotImplementedError,
    zipfile.BadZipFile,
    zlib.error,
    sh.GEOSException,
)


def check_rebuild(original, rebuilt):
    def topology(g):
        return sorted(len(p.interiors) for p in sh.get_parts(g))

    require(topology(original) == topology(rebuilt), "重铺改变了分区或避让孔")
    ratio = compare(original, rebuilt)["xor_ratio"]
    require(
        ratio < 1e-6
        and original.buffer(0.001).covers(rebuilt)
        and rebuilt.buffer(0.001).covers(original),
        "重铺前后实铜差异超限",
    )
    return ratio


def read_cam(encoded, stack):
    require(stack[0] == 1 and stack[-1] == 2, "叠层顺序未标定")
    names = [
        "Gerber_TopLayer.GTL",
        *[f"Gerber_InnerLayer{i}.G{i}" for i in range(1, len(stack) - 1)],
        "Gerber_BottomLayer.GBL",
    ]
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(encoded, validate=True))) as z:

        def read(name):
            require(z.namelist().count(name) == 1, f"制造层缺失或重复 {name}")
            require(z.getinfo(name).file_size <= 64 * 1024 * 1024, "单层制造文件过大")
            return z.read(name).decode("utf-8")

        texts = {k: read(n) for k, n in zip(stack, names, strict=True)}
        drilling = {
            kind: read(f"Drill_{kind}_Through.DRL")
            for kind in ("PTH", "NPTH")
            if f"Drill_{kind}_Through.DRL" in z.namelist()
        }
    return texts, drilling


def prepare(builder):
    doc = builder.d
    evidence = doc.legacy_evidence
    active = evidence["active"]
    parents = doc.active("POUR")

    def populated(source):
        # EPRU 会给未铺边界写空数组，编辑器可能直接省略相应的 POURED。
        # 两边都没有实铜时仍由 Builder 报 NO_POURED，绝不补入重铺出来的新铜。
        fills = source_fills(source, allow_missing=True)
        return {key: row for key, row in fills.items() if row["fill"]}

    require(
        {r.id for r in parents} == {r.id for r in active.active("POUR")},
        "编辑器与快照覆铜边界 ID 不一致",
    )
    raw = populated(doc)
    current = populated(active)
    rows = evidence["rebuilt"]
    require(all(r.get("parent") for r in rows), "重铺含无父边界的填充，无法整板复核")
    rebuilt = {r["parent"]: r for r in rows}
    require(
        raw
        and len(rebuilt) == len(rows)
        and rebuilt.keys() == current.keys() == raw.keys()
        and len(raw) == doc.editor["poured"],
        "编辑器、快照和重铺的覆铜 ID 不一致",
    )
    texts, drilling = read_cam(evidence["cam"], builder.stack)
    early = [
        p.id
        for p in parents
        if p.id in raw
        and (
            builder.cache[p.id].src["ticket"] < builder.newest_layout
            or builder.cache[p.id].rank < p.rank
        )
    ]
    require(not early or evidence.get("after"), "覆铜缓存时序可疑，缺少重铺后的制造层")
    after = (
        read_cam(evidence["after"], builder.stack) if evidence.get("after") else None
    )
    layers, units, checks = {}, {}, {}
    for layer, text in texts.items():
        stats = layers[str(layer)] = {"sha256": sha256(text.encode()).hexdigest()}
        ps = [r for r in parents if r.id in raw and r.data["layerId"] == layer]
        if not ps:
            continue
        try:
            unit, stats["pours"] = calibrate(ps, builder.cache, text)
        except ValueError as exc:
            raise ValueError(f"层 {layer} · {exc}") from exc
        for p in ps:
            key = p.id
            require(
                all(
                    active.rows[key].data[k] == p.data[k]
                    for k in ("netName", "path", "pourType")
                ),
                f"覆铜网络、边界或类型不符 {key}",
            )
            boundary = rings(p.data["path"])
            original = pour(p.data, raw[key]["fill"], boundary, verified_unit=unit)[0]
            checks[key] = {}
            for label, other in (("editor", current[key]), ("rebuilt", rebuilt[key])):
                require(other["layer"] == layer, f"覆铜层号不符 {key}")
                if other["fill"] == raw[key]["fill"]:
                    checks[key][label] = 0.0
                    continue
                shape = pour(p.data, other["fill"], boundary, verified_unit=unit)[0]
                try:
                    checks[key][label] = check_rebuild(original, shape)
                except ValueError as exc:
                    raise ValueError(f"{key} · {exc}") from exc
            units[key] = unit
        if after:
            confirm, stats["rebuilt_pours"] = calibrate(
                ps, builder.cache, after[0][layer]
            )
            require(confirm == unit, f"重铺前后覆铜单位不符 {layer}")
    require(units.keys() == raw.keys(), "存在未核对的覆铜层")
    builder.out["legacy_cam"] = {
        "layers": layers,
        "units": units,
        "xor_ratios": checks,
        "early": early,
        "matched": False,
    }
    builder.verified_units = units
    return (texts, drilling), after


def board_copper(text, outline):
    # 旧版可能在板外放置含负片的铜文字。须先确认整个文字区与板框完全分离。
    start, end = "G04 Text Start*", "G04 Text End*"
    outside = False
    if start in text or end in text:
        require(text.count(start) == text.count(end) == 1, "无法隔离铜文字")
        before, body = text.split(start)
        segment, after = body.split(end)
        prefix = (
            before.split("G04 Copper Start*")[0]
            if "G04 Copper Start*" in before
            else before
        )
        artwork = GerberFile.from_string(prefix + segment + "M02*")
        require(
            artwork.objects
            and all(type(o).__name__ == "Region" for o in artwork.objects),
            "无法确定铜文字范围",
        )
        (x, y), (u, v) = artwork.bounding_box()
        require(outline.disjoint(sh.box(x, y, u, v)), "铜文字位于板内或跨过板框")
        outside = True
        text = before + after
    return gerber(text), outside


def match_islands(islands, cam):
    parts = sh.get_parts(cam)
    require(len(parts) == len(islands) and cam.area > 0, "制造层铜岛数量不符")
    tree = sh.STRtree(parts)
    assigned = set()
    matched = {}
    diff = 0.0
    for idx, poly in islands.items():
        ids = tree.query(poly.representative_point(), predicate="within")
        require(len(ids) == 1 and int(ids[0]) not in assigned, "铜岛无法一一对应")
        i = int(ids[0])
        other = parts[i]
        require(poly.contains(other.representative_point()), "制造层铜岛反查失败")
        assigned.add(i)
        matched[idx] = other
        diff += poly.symmetric_difference(other).area
    require(diff / cam.area < 0.001, "整层铜面差异超限")
    return matched, diff / cam.area


def match_drills(board, drilling):
    plated = drills(drilling["PTH"]) if "PTH" in drilling else []
    unplated = drills(drilling["NPTH"]) if "NPTH" in drilling else []
    holes = sh.union_all(plated + unplated)
    require(len(board["cuts"]) == len(plated) + len(unplated), "钻孔数量不符")
    plated_ids = {p["id"] for p in board["pads"] + board["vias"] if p["plated"]}
    trees = {True: sh.STRtree(plated), False: sh.STRtree(unplated)}
    used = set()
    mapping = {}
    worst = 0.0
    for cut in board["cuts"]:
        uid, shape = cut["id"], cut["geometry"]
        kind = uid in plated_ids
        tree = trees[kind]
        hit = tree.query(shape.centroid, predicate="within")
        require(len(hit) == 1, f"钻孔位置或镀孔类型不符 {uid}")
        i = int(hit[0])
        require((kind, i) not in used, f"钻孔对应不唯一 {uid}")
        used.add((kind, i))
        other = tree.geometries[i]
        delta = compare(shape, other)["xor_ratio"]
        require(delta < 0.001, f"单孔几何差异超限 {uid}")
        worst = max(worst, delta)
        if kind:
            mapping[uid] = i
    require(
        mapping.keys() == plated_ids and len(mapping) == len(plated), "镀孔数量不符"
    )
    ratio = (
        compare(sh.union_all([x["geometry"] for x in board["cuts"]]), holes)[
            "xor_ratio"
        ]
        if holes.area
        else 0.0
    )
    require(ratio < 0.001, "钻孔几何差异超限")
    return holes, [d.boundary for d in plated], mapping, ratio, worst


def complete(board, reference):
    before, after = reference
    stats = board["legacy_cam"]
    verify_board(board, before, stats)
    if after:
        rebuilt = stats["rebuilt"] = {
            "layers": {
                str(k): {"sha256": sha256(v.encode()).hexdigest()}
                for k, v in after[0].items()
            },
            "units": stats["units"],
        }
        verify_board(board, after, rebuilt)
    stats["matched"] = True


def verify_board(board, reference, stats):
    texts, drilling = reference
    require(board["outline"] is not None, "缺少板框")
    require(
        {p["parent"] for p in board["pour_checks"] if p["accepted"]}
        == stats["units"].keys(),
        "存在未成功建模的覆铜",
    )
    holes, rims, mapping, ratio, worst = match_drills(board, drilling)
    stats["drills"] = {
        "count": len(board["cuts"]),
        "xor_ratio": ratio,
        "max_hole_xor_ratio": worst,
        "sha256": {k: sha256(v.encode()).hexdigest() for k, v in drilling.items()},
    }
    for layer, text in texts.items():
        metal, outside = board_copper(text, board["outline"])
        cam = metal.difference(holes)
        if layer in board.get("legacy_text_layers", []):
            require(outside, "制造层缺少铜文字区段")
        islands = {
            i["id"]: i["geometry"] for i in board["islands"] if i["layer"] == layer
        }
        try:
            matched, ratio = match_islands(islands, cam)
        except ValueError as exc:
            raise ValueError(f"层 {layer} · {exc}") from exc
        tree = sh.STRtree(list(matched.values()))
        expected = {
            mapping[t["id"]]: tap["island"]
            for t in board["links"]
            for tap in t["contacts"]
            if tap["layer"] == layer
        }
        indices = list(matched)
        for i, rim in enumerate(rims):
            hits = tree.query(rim, predicate="intersects")
            if i not in expected:
                require(not len(hits), "制造层出现未建模的孔壁接触")
                continue
            require(
                len(hits) == 1
                and indices[hits[0]] == expected[i]
                and matched[expected[i]].covers(rim),
                "镀孔与制造层的接触或铜岛归属不符",
            )
        pads = {
            p["id"]: p["geometry"]
            for p in board["primitives"]
            if p["type"] == "PAD" and p["layer"] == layer
        }
        count = 0
        for p in board["pads"]:
            if p["plated"] or layer not in p["layers"]:
                continue
            ids = [i for i in p["islands"] if i in matched]
            pad = pads[p["id"]]
            probe = pad.representative_point()
            if holes.covers(probe):
                probe = pad.difference(holes).representative_point()
            require(
                len(ids) == 1 and matched[ids[0]].contains(probe),
                f"制造层焊盘归属不符 {p['id']}",
            )
            count += 1
        stats["layers"][str(layer)].update(
            islands=len(islands),
            metal_xor_ratio=ratio,
            outside_text=outside,
            plated_contacts=len(expected),
            pad_contacts=count,
        )
