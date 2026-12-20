"""工程引用、封装实例化与按层展开。输出对象中 geometry 为 Shapely 几何。"""

from collections import defaultdict
from contextlib import contextmanager

from shapely import (
    GEOSException,
    LineString,
    Point,
    Polygon,
    get_parts,
    polygonize_full,
    set_precision,
    union_all,
)

from .geometry import (
    GRID,
    MIL,
    Pose,
    copper_path,
    pad_shape,
    path,
    positive,
    pour,
    rings,
    solid_fill,
    stroke,
    teardrop,
    xy,
)
from .parser import issue, loads, number, string

IDENTITY = Pose()
NON_COPPER = {
    "META",
    "CANVAS",
    "D3_ATTRIBUTE",
    "LAYER",
    "LAYER_3D",
    "LAYER_PHYS",
    "ACTIVE_LAYER",
    "NET",
    "PRIMITIVE",
    "GROUP",
    "SILK_OPTS",
    "PREFERENCE",
    "EQLEN_GRP",
    "DIMENSION",
    "COMPONENT",
    "PAD_NET",
    "FOOTPRINT_NET",
    "POURED",
    "RULE_TEMPLATE",
    "RULE",
    "RULE_SELECTOR",
    "PANELIZE",
    "X_NET_GROUP",
    "X_NET",
    "ELE_PLACEHOLDER",
    "NET_CLASS",
    "DIFFERENTIAL_PAIR",
}
ERRORS = (
    TypeError,
    ValueError,
    KeyError,
    IndexError,
    AttributeError,
    ArithmeticError,
    GEOSException,
)


@contextmanager
def guard(log, row, code="BAD_PRIMITIVE", **ctx):
    try:
        yield
    except ERRORS as e:
        issue(log, code, f"{row.type} {row.id} · {e}", row.src, **ctx)


def attrs(doc, log):
    result = defaultdict(dict)
    for r in doc.active("ATTR"):
        with guard(log, r, "BAD_ATTR"):
            a = r.data
            if a.get("value") is not None:
                result[string(a["parentId"])][string(a["key"])] = a["value"]
    return result


def symbol_pins(docs, sym_id):
    """离线提取 SYMBOL 文档的 {Pin Number: Pin Name} 映射，存在同名冲突时标记不确定。"""
    if not sym_id:
        return {}, False
    doc = docs.get(("SYMBOL", str(sym_id)))
    if not doc:
        return {}, False
    prop_map = attrs(doc, [])
    pins = {}
    conflicts = set()
    for p in doc.active("PIN"):
        pa = prop_map.get(p.id, {})
        num = string(pa.get("Pin Number") or pa.get("Number"))
        name = string(pa.get("Pin Name") or pa.get("Name"))
        if not num or not name:
            continue
        if num in pins and pins[num] != name:
            conflicts.add(num)
        else:
            pins[num] = name
    for num in conflicts:
        pins.pop(num, None)
    return pins, bool(conflicts)


def schematic_index(project, docs):
    result = defaultdict(list)
    pages = []
    profile = project["profile"]
    for (t, u), d in docs.items():
        if t != "SCH_PAGE":
            continue
        link = profile["sheets"].get(u, {})
        sch = link.get("schematic_uuid", d.one("META").get("schematic"))
        board = profile["schematics"].get(str(sch), {}).get("board")
        a = attrs(d, project["diagnostics"])
        parts = []
        for r in d.active("COMPONENT"):
            prop = a[r.id]
            item = {"source": r.src, "attributes": prop, "raw": r.data}
            parts.append(item)
            for attr, kind in [
                ("Device", "DEVICE"),
                ("Symbol", "SYMBOL"),
                ("Footprint", "FOOTPRINT"),
            ]:
                target = prop.get(attr)
                if target and (kind, str(target)) not in docs:
                    issue(
                        project["diagnostics"],
                        "PAGE_REF",
                        f"图页引用缺失 {kind} {target}",
                        r.src,
                        "warning",
                    )
            if board and prop.get("Designator"):
                result[str(board), str(prop["Designator"])].append(item)
        pages.append({"uuid": u, "schematic": sch, "board": board, "components": parts})
    project["pages"] = pages
    return result


def layer_stack(d, log):
    layers = {}
    phys = {}
    for r in d.active("LAYER", "LAYER_PHYS"):
        with guard(log, r):
            if r.type == "LAYER_PHYS":
                phys[int(r.parts(2)[0])] = r.data
            else:
                # 有的文档仅在复合键中提供层号。保留原载荷，不补写工程。
                n = r.data.get("layerId")
                if r.id.startswith("["):
                    origin = r.parts(2)[0]
                    if type(origin) is not int or ("layerId" in r.data and origin != n):
                        raise ValueError("层号与复合 ID 冲突")
                    n = origin
                if type(n) != int or (
                    "layerId" in r.data and type(r.data["layerId"]) is not int
                ):
                    raise ValueError("层号非法")
                layers[n] = r.data
    ids = {1, 2}
    for n, row in layers.items():
        if row.get("use", True) and row.get("layerType") in ("SIGNAL", "PLANE"):
            ids.add(n)
    if all(n in phys and type(phys[n].get("zIndex")) == int for n in ids):
        order = sorted(ids, key=lambda i: phys[i]["zIndex"])
    else:
        order = [1, *sorted(ids - {1, 2}), 2]
    return order, [
        {"id": n, "layer": layers.get(n), "physical": phys.get(n)}
        for n in sorted(set(layers) | ids)
    ]


def copper_layers(data, stack):
    skip = data.get("unusedInnerLayers", [])
    if not isinstance(skip, list) or any(
        type(i) is not int or i not in stack[1:-1] for i in skip
    ):
        raise ValueError("非法或未知 unusedInnerLayers")
    return [i for i in stack if i not in skip]


def footprint_layers(fp, replacements, targets):
    """老封装可能只在复合 ID 中写层号。层替换仅在当前实例生效。"""
    if not isinstance(replacements, dict):
        raise TypeError("封装层替换表格式非法")
    custom = set()
    for row in fp.active("LAYER"):
        if row.data.get("layerType") != "CUSTOM":
            continue
        origin = row.parts(2)[0]
        if type(origin) is not int or row.data.get("layerId", origin) != origin:
            raise ValueError("封装自定义层号不一致")
        custom.add(origin)
    # 禁止把保留层、铜层或未知层伪装为自定义层从而跳过导电几何。
    origins = {str(i): i for i in custom if 71 <= i <= 270}
    resolved = {i: i for i in origins.values() if targets.get(i, "CUSTOM") == "CUSTOM"}
    for src, dst in replacements.items():
        # 仅在板层声明同时证明两端均为同侧丝印/装配层时接受。
        # expand 仍逐项检查图元类型、网络映射和板框，铜层不走此路径。
        auxiliary = {
            "3": (9, "TOP_SILK", "TOP_ASSEMBLY"),
            "4": (10, "BOTTOM_SILK", "BOTTOM_ASSEMBLY"),
        }
        if src in auxiliary and type(dst) is int:
            target, old_type, new_type = auxiliary[src]
            if (
                dst == target
                and targets.get(int(src)) == old_type
                and targets.get(dst) == new_type
            ):
                resolved[int(src)] = dst
                continue
        if (
            type(dst) is not int
            or not 71 <= dst <= 270
            or src not in origins
            or targets.get(dst) != "CUSTOM"
        ):
            raise ValueError(f"未确认的封装层替换 {src} → {dst}")
        resolved[origins[src]] = dst
    return resolved


def confirmed_hole(editor, component, pad, center):
    """仅用编辑器引脚核对实例。钻孔直径和实际扣孔位置仍来自封装。"""
    if editor is None or component is None:
        return False
    cid = component["id"]
    return any(
        pin["component"] == cid
        and pin["id"] == cid + pad.id
        and pin["num"] == str(pad.data["num"])
        and pin["net"] == ""
        and pin.get("layer") == 12
        # 编辑器中心读数按 0.1 mil 取整。
        and all(
            abs(x * MIL - y) <= 0.05 * MIL + GRID
            for x, y in zip(pin["xy_mil"], center, strict=True)
        )
        for pin in editor["pins"]
    )


class Builder:
    def __init__(self, d, project, docs, schematics, *, verified_units=None):
        self.d = d
        self._symbol_pin_cache = {}
        # The conversion to a directory project can preserve the old PCB
        # records. Pad units follow DOCHEAD, not the presence of an editor.
        self.legacy_pads = d.head.get("editVersion") == "3.2.91"
        self.legacy = d.editor is not None and self.legacy_pads
        self.verified_units = verified_units or {}
        self.review_candidates = None
        self.docs = docs
        self.sch = schematics
        meta = d.one("META")
        link = project["profile"]["pcbs"].get(d.id, {})
        board = link.get("board", meta.get("board", ""))
        self.log = [
            diag for diag in project["diagnostics"] if diag["source"].get("doc") == d.id
        ]
        self.stack, layers = layer_stack(d, self.log)
        self.layer_types = {
            row["id"]: (row["layer"] or {}).get("layerType") for row in layers
        }
        self.out = {
            "uuid": d.id,
            "name": link.get("title") or meta.get("title") or d.id,
            "board": board,
            "source": d.src,
            "edit_version": d.head.get("editVersion"),
            "canvas": d.one("CANVAS"),
            "layers": layers,
            "stack": self.stack,
            "components": [],
            "pads": [],
            "vias": [],
            "primitives": [],
            "cuts": [],
            "diagnostics": self.log,
            "pour_checks": [],
            "declared_nets": {},
            "outline": None,
            "outline_sources": [],
            "attributes": [{"source": r.src, "raw": r.data} for r in d.active("ATTR")],
        }
        self.edges = []
        if d.editor is not None:
            self.out["editor"] = d.editor
        self.outlines = []
        self.pending = {}
        self.cache = {}
        self.attr = attrs(d, self.log)
        for r in d.active("NET", "PAD_NET", "FOOTPRINT_NET", "POURED"):
            with guard(self.log, r, "BAD_REFERENCE"):
                if r.type == "NET":
                    name = string(r.parts(2)[0])
                    self.out["declared_nets"][name] = {"raw": r.data, "source": r.src}
                elif r.type == "POURED":
                    self.cache[string(r.parts(2)[0])] = r
                else:
                    self.pending[
                        tuple(map(string, r.parts(4 if r.type == "PAD_NET" else 3)))
                    ] = r
        self.used = set()
        self.latest_layout = max(
            (
                r
                for r in d.rows.values()
                if r.type
                in {
                    "BOARD",
                    "COMPONENT",
                    "PAD",
                    "PAD_NET",
                    "FOOTPRINT_NET",
                    "VIA",
                    "FILL",
                    "TEARDROP",
                    "LINE",
                    "ARC",
                    "POLY",
                    "REGION",
                    "POUR",
                    "RULE",
                    "RULE_TEMPLATE",
                    "RULE_SELECTOR",
                    "LAYER",
                    "LAYER_PHYS",
                    "BOARD_OUTLINE",
                }
            ),
            key=lambda r: r.rank,
            default=None,
        )
        self.newest_layout = (
            self.latest_layout.src["ticket"] if self.latest_layout else 0
        )
        if d.head.get("editVersion") != "4.1.126" and not d.legacy_evidence:
            issue(
                self.log,
                "OTHER_VERSION",
                "此编辑版本未经实测，须对照实际制造层",
                d.src,
                "warning",
            )
        for row in d.active("PREFERENCE", "PRIMITIVE"):
            field = "display" if row.type == "PRIMITIVE" else "preferenceConfig"
            if field not in row.data:
                issue(
                    self.log,
                    "DISPLAY_FIELD",
                    f"缺失显示字段 {field}",
                    row.src,
                    "warning",
                )

    def primitive(self, row, uid, net, layer, geom, role="copper", **extra):
        if geom.is_empty or not geom.is_valid:
            raise ValueError("空或非法几何")
        if role == "copper" and layer not in self.stack:
            raise ValueError(f"非活动铜层 {layer}")
        self.out["primitives"].append(
            dict(
                id=uid,
                type=row.type,
                net=net,
                layer=layer,
                role=role,
                geometry=geom,
                source=row.src,
                raw=row.data,
                **extra,
            )
        )

    def component(self, r):
        d = r.data
        a = {**d.get("attrs", {}), **self.attr[r.id]}
        ref = string(a.get("Designator") or r.id)
        if not a.get("Designator"):
            issue(self.log, "NO_REF", "缺少位号，以图元 ID 标识", r.src, "warning")
        did = a.get("Device")
        if not did and a.get("DeviceName"):
            dn = a["DeviceName"]
            did = (loads(dn) if isinstance(dn, str) else dn).get("uuid")
        dev = self.docs.get(("DEVICE", did))
        if did and not dev:
            issue(self.log, "MISSING_DEVICE", f"找不到器件库 {did}", r.src)
        matching = self.sch[str(self.out["board"]), ref]
        if len(matching) > 1:
            matching = [
                x
                for x in matching
                if x["attributes"].get("Unique ID") == a.get("Unique ID")
            ]
        sheet = matching[0] if len(matching) == 1 else None
        if sheet and did and sheet["attributes"].get("Device", did) != did:
            issue(self.log, "DEVICE_MISMATCH", f"{ref} 原理图与 PCB 器件不一致", r.src)
            sheet = None
        meta = dev.one("META") if dev else {}
        props = {
            **meta.get("attributes", {}),
            **(sheet["attributes"] if sheet else {}),
            **a,
        }
        fid = props.get("Footprint")
        fp = self.docs.get(("FOOTPRINT", fid))
        if d["layerId"] not in (1, 2):
            raise ValueError("器件层号非顶底层")
        pose = Pose(*xy(d, "x", "y"), number(d["angle"]), d["layerId"] == 2)
        sym_id = props.get("Symbol") or meta.get("attributes", {}).get("Symbol")
        if sym_id not in self._symbol_pin_cache:
            self._symbol_pin_cache[sym_id] = symbol_pins(self.docs, sym_id)
        pin_names, pin_conflict = self._symbol_pin_cache[sym_id]
        c = {
            "id": r.id,
            "ref": ref,
            "device": did,
            "footprint_id": fid,
            "footprint": fp.one("META").get("title") if fp else None,
            "part": props.get("Manufacturer Part") or meta.get("title"),
            "lcsc": props.get("Supplier Part") or props.get("LCSC Part"),
            "value": props.get("Value") or props.get("Resistance") or props.get("阻值"),
            "attributes": props,
            "pin_names": dict(pin_names),
            "pin_names_conflict": pin_conflict,
            "sheet": sheet and sheet["source"],
            "source": r.src,
            "raw": d,
            "center_mm": [pose.x, pose.y],
            "angle": pose.degrees,
            "layer": d["layerId"],
        }
        self.out["components"].append(c)
        if props.get("Symbol") and ("SYMBOL", props["Symbol"]) not in self.docs:
            issue(self.log, "MISSING_SYMBOL", f"{ref} 找不到符号库", r.src, "warning")
        if not fp:
            raise ValueError(f"{ref} 找不到封装 {fid}")
        auxiliary = footprint_layers(
            fp, d.get("layerIdReplacements", {}), self.layer_types
        )
        for part in fp.active():
            with guard(self.log, part, component=r.id):
                if variants := fp.pad_variants(part.id):
                    part = self.select_pad(variants, c)
                    if part is None:
                        continue
                self.expand(part, pose, c, auxiliary)

    def select_pad(self, variants, component):
        """仅允许 PCB 自身封装比图页多出明确的内层隐藏列表。"""
        local = [v for v in variants if v.src["file"] == component["source"]["file"]]

        def attrs(r):
            return {k: v for k, v in r.data.items() if k != "unusedInnerLayers"}

        ctx = {
            "component": component["id"],
            "ref": component["ref"],
            "variants": [v.src for v in variants],
        }
        if (
            local
            and local[0].data.get("layerId") == 12
            and "unusedInnerLayers" in local[0].data
            and all(v.data == local[0].data for v in local)
            and all(
                attrs(v) == attrs(local[0])
                and (
                    v in local
                    or v.src["file"].lower().endswith(".epcb2")
                    or (
                        v.src["file"].lower().endswith(".esch2")
                        and (
                            "unusedInnerLayers" not in v.data or v.data == local[0].data
                        )
                    )
                )
                for v in variants
            )
        ):
            copper_layers(local[0].data, self.stack)
            issue(
                self.log,
                "PCB_PAD_LAYERS",
                "采用当前 PCB 内嵌焊盘的显式内层设置",
                local[0].src,
                "info",
                **ctx,
            )
            return local[0]
        issue(
            self.log,
            "CONFLICT",
            "当前实例的焊盘定义存在无法裁定的冲突",
            variants[0].src,
            **ctx,
        )
        return None

    def pad(self, r, uid, net, pose, c, layer, mapping):
        d = r.data
        local = Pose(*xy(d, "centerX", "centerY"), number(d["padAngle"]))
        center = pose.point((local.x, local.y))
        if layer not in (1, 2, 12):
            raise ValueError("非法焊盘层")
        layers = copper_layers(d, self.stack) if layer == 12 else [layer]
        hole = d["hole"]
        drill = None
        if hole is not None and not isinstance(hole, dict):
            raise ValueError("非法孔描述")
        if hole is not None and (hole["width"] or hole["height"]):
            if layer != 12:
                raise ValueError("单层焊盘带孔")
            offset = Pose(
                *xy(d, "padOffsetX", "padOffsetY"), number(d.get("relativeAngle") or 0)
            )
            drill = pose.apply(local.apply(offset.apply(pad_shape(hole))))
        if drill is not None and type(d.get("plated")) is not bool:
            raise ValueError("钻孔金属化标记缺失或非法")
        plated = drill is not None and d["plated"]
        shapes = {}
        for special in d.get("specialPad", []):
            a, b = sorted(
                self.stack.index(pose.layer(special[k]))
                for k in ("startLayer", "endLayer")
            )
            for i in self.stack[a : b + 1]:
                shapes[i] = special["pad"]
        # 单文件工程的空网定位孔可为等径镀孔。新版另要求有对应的器件引脚。
        # 钻后不剩铜面，仍须从各层扣孔并检查是否意外触壁。
        default = d["defaultPad"]
        drill_only = (
            plated
            and not net
            and hole["holeType"] == "ROUND"
            and d["padOffsetX"] == d["padOffsetY"] == 0
            and default["padType"] == "ELLIPSE"
            and default["width"] == default["height"] == hole["width"]
            and (self.legacy_pads or confirmed_hole(self.d.editor, c, r, center))
        )
        copper = []
        for i in layers:
            spec = shapes.get(i, default)
            shape = pad_shape(spec, relative_radius=self.legacy_pads)
            # EasyEDA Pro 的 POLYGON 焊盘路径点已位于所属封装/板文档坐标系中，
            # 不应再叠加焊盘自身的 centerX/centerY/padAngle 平移旋转；钻孔仍按局部原点偏移。
            g = (
                pose.apply(shape)
                if spec.get("padType") == "POLYGON"
                else pose.apply(local.apply(shape))
            )
            if drill_only:
                if not (
                    spec["padType"] == "ELLIPSE"
                    and spec["width"] == spec["height"] <= hole["width"]
                ):
                    raise ValueError("等径孔含无法确认的分层焊盘")
                continue
            if plated and not g.contains_properly(drill):
                raise ValueError("金属化孔超出焊盘")
            copper.append((i, g))
        self.out["pads"].append(
            {
                "id": uid,
                "num": str(d["num"]),
                "ref": c and c["ref"],
                "component": c and c["id"],
                "net": net,
                "center_mm": center,
                "angle": (pose.degrees + (-1 if pose.bottom else 1) * local.degrees)
                % 360,
                "layers": [] if drill_only else layers,
                **({"drill_only": True} if drill_only else {}),
                "source": r.src,
                "raw": d,
                "mapping": mapping and mapping.src,
                "plated": plated,
                "drill": drill,
            }
        )
        if drill is not None:
            self.cut(r, uid, drill, self.stack)
        if drill_only:
            issue(
                self.log,
                "DRILL_ONLY",
                "空网等径镀孔，仅扣孔，无独立铜环",
                r.src,
                "info",
                pad=uid,
                xy_mm=center,
            )
        for i, g in copper:
            self.primitive(r, uid, net, i, g)

    def cut(self, r, uid, geom, layers):
        self.out["cuts"].append(
            {"id": uid, "geometry": geom, "layers": layers, "source": r.src}
        )

    def via(self, r, uid, net, pose):
        d = r.data
        if d["viaType"] not in ("NORMAL", "SUTURE"):
            raise ValueError("盲埋孔起止层需按规则核实")
        if d.get("ruleName") and len(self.stack) > 2:
            raise ValueError("多层过孔命名规则待核实")
        center = pose.point(xy(d, "centerX", "centerY"))
        h = positive(d["holeDiameter"]) * MIL
        w = positive(d["viaDiameter"]) * MIL
        if w <= h:
            raise ValueError("过孔没有铜环")
        drill = stroke(Point(center), h)
        layers = copper_layers(d, self.stack)
        self.cut(r, uid, drill, self.stack)
        self.out["vias"].append(
            {
                "id": uid,
                "net": net,
                "center_mm": center,
                "layers": layers,
                "plated": True,
                "diameter_mm": w,
                "hole_mm": h,
                "source": r.src,
                "drill": drill,
            }
        )
        for n in layers:
            self.primitive(r, uid, net, n, stroke(Point(center), w))

    def expand(self, r, pose=IDENTITY, c=None, auxiliary=None):
        t = r.type
        d = r.data
        if t in NON_COPPER:
            return
        layer = pose.layer(d.get("layerId"))
        uid = c["id"] + "/" + r.id if c else r.id
        if c and auxiliary and layer in auxiliary:
            if (
                type(layer) is not int
                or t not in ("POLY", "FILL", "LINE", "ARC", "STRING", "ATTR", "IMAGE")
                or d.get("netName", "" if t in ("STRING", "ATTR", "IMAGE") else None)
                != ""
                or (c["id"], r.id) in self.pending
                or d.get("polyType") == "BOARD_OUTLINE"
                or layer in self.stack
            ):
                raise ValueError(f"自定义层 {layer} 含未核实的图元或网络")
            self.out.setdefault("footprint_auxiliary", []).append(
                {"id": uid, "source": r.src, "origin": layer, "layer": auxiliary[layer]}
            )
            return
        if self.legacy and "legacy_cam" in self.out:
            if t == "STRING" and layer in self.stack and not c:
                # 仅当制造文件的整个文字区都在板外时才允许排除，见 complete()。
                self.out.setdefault("legacy_text_layers", []).append(layer)
                return
            if (
                c
                and t in ("POLY", "FILL")
                and layer in (71, 76)
                and layer not in self.stack
                and d.get("netName") == ""
                and (c["id"], r.id) not in self.pending
            ):
                self.out.setdefault("legacy_auxiliary", []).append(
                    {"source": r.src, "layer": layer, "id": uid}
                )
                return
        if t in ("ATTR", "STRING", "IMAGE") and layer not in self.stack:
            return
        if t == "ATTR" and not (d.get("keyVisible") or d.get("valueVisible")):
            return
        if t in ("BOARD", "BOARD_OUTLINE") or (
            t == "POLY" and d.get("polyType") == "BOARD_OUTLINE"
        ):
            seq = d["path"]
            if t == "POLY" or not isinstance(seq[0], list):
                line = pose.apply(path(seq))
                if not line.is_closed:
                    line = LineString([*line.coords, line.coords[0]])
                self.edges.append(line)
            else:
                self.outlines.append(pose.apply(rings(seq)))
            self.out["outline_sources"].append({"source": r.src, "raw": d})
            return
        if t in ("LINE", "ARC", "POLY") and layer == 11:
            self.edges.append(pose.apply(copper_path(d, t)))
            self.out["outline_sources"].append({"source": r.src, "raw": d})
            return
        if t == "REGION":
            if d["regionType"] not in ("PROHIBIT", "CONSTRAINT"):
                raise ValueError("未知约束类型")
            positive(d["width"])
            self.primitive(
                r, uid, "", layer, pose.apply(rings(d["path"])), "constraint"
            )
            return
        if t == "FILL" and layer == 12:
            if d["fillStyle"] != "SOLID":
                raise ValueError("多层挖槽类型未知")
            if number(d.get("width", 0)) < 0:
                raise ValueError("负线宽")
            self.cut(r, uid, pose.apply(rings(d["path"], True)), self.stack)
            return
        if t not in ("LINE", "ARC", "POLY", "FILL", "TEARDROP", "PAD", "VIA", "POUR"):
            raise ValueError("未支持的记录或潜在导电几何")
        if t not in ("VIA", "PAD") and layer not in self.stack:
            if layer in (
                3,
                4,
                5,
                6,
                7,
                8,
                9,
                10,
                13,
                14,
                48,
                49,
                50,
                51,
                52,
                53,
                54,
                55,
                56,
                57,
                58,
                59,
            ):
                return
            raise ValueError(f"未知、缺失或停用层 {layer}")
        net = string(d["netName"])
        mapping = None
        if c:
            if t == "PAD":
                k = (c["id"], str(d["num"]), r.id)
                if k not in self.pending:
                    k = (*k[:2], "")
            else:
                k = (c["id"], r.id)
            mapping = self.pending.get(k)
            if mapping:
                self.used.add(k)
                net = string(mapping.data["padNet" if t == "PAD" else "net"])
            elif t == "PAD":
                issue(
                    self.log,
                    "NO_PAD_NET",
                    f"{c['ref']}.{d['num']} 缺失 PAD_NET",
                    r.src,
                    component=c["id"],
                )
        if t == "PAD":
            self.pad(r, uid, net, pose, c, layer, mapping)
        elif t == "VIA":
            self.via(r, uid, net, pose)
        elif t in ("LINE", "ARC", "POLY"):
            g = pose.apply(copper_path(d, t))
            width = positive(d["width"]) * MIL
            self.primitive(
                r, uid, net, layer, stroke(g, width), centerline=g, width_mm=width
            )
        elif t == "FILL":
            if d["fillStyle"] != "SOLID" or d.get("isBridgingCopper"):
                raise ValueError("未支持的填充或桥接铜")
            self.primitive(r, uid, net, layer, pose.apply(solid_fill(d)))
        elif t == "TEARDROP":
            self.primitive(r, uid, net, layer, pose.apply(teardrop(d)))
        elif t == "POUR":
            boundary = pose.apply(rings(d["path"]))
            self.primitive(r, uid, net, layer, boundary, "boundary")
            cached = self.cache.pop(r.id, None) if not c else None
            audit = {
                "parent": uid,
                "net": net,
                "layer": layer,
                "boundary": r.src,
                "cache": cached and cached.src,
                "latest": self.latest_layout.src if self.latest_layout else None,
                "candidates": [],
                "accepted": False,
            }
            self.out["pour_checks"].append(audit)
            if not cached or not cached.data.get("pourFill"):
                audit["reason"] = "缺少或空缓存"
                issue(
                    self.log,
                    "NO_POURED",
                    "缺少有效 POURED，请在工程副本重铺并保存",
                    r.src,
                    net=net,
                    layer=layer,
                    parent=uid,
                )
                return
            candidates = None
            try:
                unit = self.verified_units.get(uid)
                if self.d.editor is not None and not (
                    unit is not None and "legacy_cam" in self.out
                ):
                    raise ValueError("单文件工程覆铜未通过重铺和制造层复核")
                if (
                    self.d.editor is None
                    and self.d.head.get("editVersion") != "4.1.126"
                ):
                    raise ValueError("缓存版本未标定，需独立核对制造层")
                if (
                    cached.data.get("invalid", False) is not False
                    or cached.data.get("isValid", True) is not True
                ):
                    raise ValueError("缓存显式失效或有效标志非法")
                early = (
                    cached.src["ticket"] < self.newest_layout or cached.rank < r.rank
                )
                audit.update(early=early, verified_unit=unit)
                if self.review_candidates is not None and unit is None:
                    candidates = []
                g, check = pour(
                    d,
                    cached.data["pourFill"],
                    boundary,
                    verified_unit=unit,
                    checks=audit["candidates"],
                    candidates=candidates,
                )
                if early and unit is None:
                    raise ValueError("缓存早于版图或父边界，需在副本重铺复验")
                self.primitive(
                    cached, cached.id, net, layer, g, parent=uid, calibration=check
                )
                audit["accepted"] = True
            except ERRORS as exc:
                audit["reason"] = str(exc)
                if (
                    candidates is not None
                    and len(candidates) == 1
                    and len(audit["candidates"]) == 2
                ):
                    self.review_candidates[uid] = candidates[0]
                issue(
                    self.log,
                    "BAD_POURED",
                    f"POURED {uid} · {exc}",
                    cached.src,
                    net=net,
                    layer=layer,
                    parent=uid,
                    boundary=r.src,
                )

    def build(self):
        for r in self.d.active():
            with guard(
                self.log, r, net=r.data.get("netName"), layer=r.data.get("layerId")
            ):
                if r.type == "COMPONENT":
                    self.component(r)
                else:
                    self.expand(r)
        inactive = []
        active = self.d.legacy_evidence["active"] if "legacy_cam" in self.out else None
        for k in sorted(self.pending.keys() - self.used):
            row = self.pending[k]
            if active and row.type == "PAD_NET" and row.id not in active.rows:
                inactive.append({"source": row.src, "raw": row.data})
                continue
            issue(
                self.log, "DANGLING_NET", "网络映射找不到所属图元", self.pending[k].src
            )
        if inactive:
            issue(
                self.log,
                "INACTIVE_PAD_NET",
                f"导出中有 {len(inactive)} 条未被实例使用且不在编辑器当前源码中的焊盘映射",
                inactive[0]["source"],
                "info",
                records=inactive,
            )
        removed = []
        for parent, r in self.cache.items():
            row = self.d.rows.get(parent)
            if row and row.type == "POUR" and row.data is None and row.rank >= r.rank:
                removed.append({"cache": r.src, "deletion": row.src})
            else:
                issue(
                    self.log,
                    "ORPHAN_CACHE",
                    "找不到可用父覆铜，已排除",
                    r.src,
                    "warning",
                    parent=parent,
                )
        if removed:
            issue(
                self.log,
                "DELETED_POUR_CACHE",
                f"排除 {len(removed)} 个父覆铜已删除的缓存",
                removed[0]["cache"],
                "info",
                count=len(removed),
                records=removed,
            )
        with guard(self.log, self.d, "OUTLINE"):
            if self.edges:
                polygons, *rest = polygonize_full(
                    [set_precision(g, GRID) for g in self.edges]
                )
                if any(not g.is_empty for g in rest):
                    raise ValueError("板框存在断边或自交")
                # polygonize 也返回孔内的面，按环嵌套深度重新取奇偶。
                g = Polygon()
                for part in get_parts(polygons):
                    g = g.symmetric_difference(Polygon(part.exterior))
                self.outlines.append(g)
            if self.outlines:
                g = union_all(self.outlines)
                if not g.is_valid or g.is_empty:
                    raise ValueError("无效板框")
                self.out["outline"] = g
                x, y, u, v = g.bounds
                self.out["size_mm"] = [round(u - x, 8), round(v - y, 8)]
            else:
                issue(
                    self.log,
                    "NO_OUTLINE",
                    "无板框，显示未裁剪图元",
                    self.d.src,
                    "warning",
                )
        return self.out
