"""双侧实铜的差分采样端口。逻辑网络只筛选候选，物理区域决定连通性。"""

from dataclasses import dataclass
from itertools import pairwise

import numpy as np
import shapely as sh

from .model import Contact, DCError, scalar
from .stack import barrels, layers_for, terminal
from .triangles import MAX_NODES


@dataclass
class Assembly:
    layers: dict
    islands: list
    barrels: list
    electrodes: list
    probes: dict
    channels: list
    corrections: list


def keys(obj, required, optional=()):
    if not isinstance(obj, dict):
        raise DCError("CONFIG", "需要 JSON 对象")
    if missing := set(required) - obj.keys():
        raise DCError("MISSING", "缺少 " + ", ".join(sorted(missing)))
    if extra := obj.keys() - set(required) - set(optional):
        raise DCError("CONFIG", "未知字段 " + ", ".join(sorted(extra)))


def settings(cfg):
    keys(
        cfg,
        ("engine", "pcb", "stackup", "rho_ohm_m", "steps_mm", "channels", "cases_a"),
        (
            "via_plating_um",
            "via_rho_ohm_m",
            "hole_scale",
            "via_diameters_mm",
            "origins",
            "input_sha256",
            "comparison",
            "sensitivity",
            "external_return",
            "adaptive_vertices",
        ),
    )
    if (
        cfg["engine"] != "differential"
        or not isinstance(cfg["pcb"], str)
        or not cfg["pcb"].strip()
    ):
        raise DCError("CONFIG", "需指定 differential 和 PCB")
    scalar(cfg["rho_ohm_m"], "rho_ohm_m")
    scalar(cfg.get("hole_scale", 1), "hole_scale")
    steps = cfg["steps_mm"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= 8:
        raise DCError("MESH_STEP", "需要 1 至 8 档步长")
    for h in steps:
        scalar(h, "steps_mm")
    if any(x <= y for x, y in pairwise(steps)):
        raise DCError("MESH_STEP", "网格步长须严格递减")
    if "adaptive_vertices" in cfg:
        targets = cfg["adaptive_vertices"]
        if (not isinstance(targets, list) or not 3 <= len(targets) <= 8
                or any(type(t) is not int or t <= 0 for t in targets)
                or any(b * 4 < a * 5 for a, b in pairwise(targets))):
            raise DCError("MESH_STEP", "adaptive_vertices 需要 3 至 8 档正整数，每档至少增加 25%")
        if targets[-1] > MAX_NODES:
            raise DCError("MESH_LIMIT", "局部加密目标超出节点预算", refinement="adaptive",
                          requested_nodes=targets[-1], available_nodes=MAX_NODES)
    if not isinstance(cfg["channels"], list) or not cfg["channels"]:
        raise DCError("CONFIG", "至少需要一个通道")
    names = set()
    for c in cfg["channels"]:
        keys(
            c,
            (
                "name",
                "sources",
                "sink",
                "shunt_in",
                "shunt_out",
                "sense_plus",
                "sense_minus",
                "ohm",
                "direction",
                "polarity",
            ),
            ("output", "adc", "evidence"),
        )
        name = c["name"]
        if not isinstance(name, str) or not name.strip() or name in names:
            raise DCError("CONFIG", "通道名须非空且唯一")
        names.add(name)
        scalar(c["ohm"], name + ".ohm")
        for tag in ("direction", "polarity"):
            if type(c[tag]) is not int or c[tag] not in (1, -1):
                raise DCError("CONFIG", name + "." + tag + " 必须为 ±1")
        src = c["sources"]
        if (
            not isinstance(src, list)
            or not src
            or any(not isinstance(p, dict) for p in src)
        ):
            raise DCError("PORT", name + " 需给出入口列表")
        if abs(sum(scalar(p.get("weight"), "weight") for p in src) - 1) > 1e-12:
            raise DCError("PORT", name + " 入口电流权重之和须为 1")
        if ("output" in c) != ("adc" in c):
            raise DCError("MISSING", "OUT 与 ADC 需一起指定")
    if not isinstance(cfg["cases_a"], list) or not cfg["cases_a"]:
        raise DCError("CONFIG", "至少需要一组工况")
    for case in cfg["cases_a"]:
        keys(case, names)
        for k, v in case.items():
            scalar(v, k, signed=True)
    for field in ("origins", "comparison", "sensitivity", "via_diameters_mm"):
        if field in cfg and not isinstance(cfg[field], dict):
            raise DCError("CONFIG", field + " 需要对象")
    for label, variation in cfg.get("sensitivity", {}).items():
        if not isinstance(variation, dict) or not variation:
            raise DCError("CONFIG", label + " 需要材料变化比例")


def resolve(board, layers, p, *, shunt=False, feed=False):
    keys(
        p,
        ("net", "layer", "pad"),
        {"ref", "id"}
        | ({"weight"} if feed else set())
        | ({"contact_mm"} if shunt else set()),
    )
    if not isinstance(p["net"], str) or not p["net"].strip():
        raise DCError("PORT", "网络不能为空")
    spec = {k: v for k, v in p.items() if k in {"ref", "layer", "id", "pad"}}
    c = terminal(board, p["net"], layers, spec, False)
    if "contact_mm" in p:
        # Explicit PCB-axis rectangle, relative to physical pad centre. No inferred solder geometry.
        r = p["contact_mm"]
        if not isinstance(r, list) or len(r) != 4:
            raise DCError("PORT", "contact_mm 需 [dx,dy,宽,高]")
        dx, dy, w, h = [scalar(v, "contact_mm", signed=i < 2) for i, v in enumerate(r)]
        x, y = np.array(c.spec["center_mm"]) + [dx, dy]
        area = sh.box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        if not c.geometry.covers(area) or not area.area:
            raise DCError("PORT", "接触区超出实际焊盘或落入钻孔", port=p)
        c = Contact(area, dict(c.spec, contact_mm=r), c.island)
    return c


def condition(islands, contacts, links):
    """仅处理亚纳米重复边。保持拓扑、原孔周和电极边界，记录实际面积差。"""
    patches, changes = [], []
    for i in islands:
        original = sh.set_precision(i["geometry"], 0)
        if (
            np.linalg.norm(
                np.diff(np.array(original.exterior.coords), axis=0), axis=1
            ).min()
            >= 1e-6
        ):
            patches.append(i)
            continue
        simple = sh.Polygon(
            original.exterior.simplify(1e-7, preserve_topology=True), original.interiors
        )
        delta = original.symmetric_difference(simple)
        rims = [
            l["rim"] for l in links if any(uid == i["id"] for _, uid in l["contacts"])
        ]
        protected = [c.geometry for c in contacts if c.island == i["id"]] + rims
        if (
            not simple.is_valid
            or len(simple.interiors) != len(original.interiors)
            or delta.area > original.area * 1e-9
            or original.boundary.hausdorff_distance(simple.boundary) > 1e-7
            or any(
                not delta.is_empty and delta.intersects(sh.set_precision(g, 0))
                for g in protected
            )
        ):
            raise DCError(
                "MESH_BOUNDARY", "极小边处理影响端口、孔周或铜面", island=i["id"]
            )
        changes.append(
            {
                "island": i["id"],
                "area_delta_mm2": delta.area,
                "relative": delta.area / original.area,
            }
        )
        patches.append(dict(i, geometry=simple))
    return patches, changes


def build(board, cfg):
    settings(cfg)
    if cfg["pcb"] not in (board["name"], board["uuid"]):
        raise DCError("PCB", "板与工况不匹配")
    if board["blocked"]:
        issues = [d for d in board["diagnostics"] if d["level"] == "error"]
        raise DCError(
            "BLOCKED",
            "存在阻断项 " + ", ".join(d["code"] for d in issues),
            diagnostics=issues,
        )
    if board["outline"] is None:
        raise DCError("OUTLINE", "缺少板框")
    copper = board["islands"]
    electrodes, probes, channels = [], {}, []

    def region(c):
        return copper[c.island]["region"]

    def electrode(c):
        for i, e in enumerate(electrodes):
            if c.island == e.island and c.geometry.intersects(e.geometry):
                if c.spec["id"] == e.spec["id"] and c.geometry.equals(e.geometry):
                    return i
                raise DCError("SHORT", "独立等电位接触区相交", a=c.spec, b=e.spec)
        electrodes.append(c)
        return len(electrodes) - 1

    if "external_return" in cfg:
        external = resolve(board, board["stack"], cfg["external_return"])
    for index, ch in enumerate(cfg["channels"]):
        name = ch["name"]

        def port(k, ch=ch):
            return resolve(board, board["stack"], ch[k], shunt=k.startswith("shunt_"))

        try:
            a, b = port("shunt_in"), port("shunt_out")
            plus, minus = port("sense_plus"), port("sense_minus")
            inlet = [
                resolve(board, board["stack"], p, feed=True) for p in ch["sources"]
            ]
            sink = port("sink")
            if a.spec["net"] == b.spec["net"] or a.spec["ref"] != b.spec["ref"]:
                raise DCError("SHUNT", "分流器须为同一器件的两侧独立网络")
            if any(region(s) != region(a) for s in inlet) or region(sink) != region(b):
                raise DCError("OPEN", "电流端子与分流焊盘物理断开或接错侧")
            ordered = (a, b) if ch["polarity"] == 1 else (b, a)
            if list(map(region, ordered)) != [region(plus), region(minus)]:
                raise DCError("POLARITY", "IN+、IN− 与声明极性或分流铜区不符")
            trace = {}
            if "output" in ch:
                out, adc = port("output"), port("adc")
                if (
                    region(out) != region(adc)
                    or out.spec["ref"] != plus.spec["ref"]
                    or plus.spec["ref"] != minus.spec["ref"]
                    or region(out) in {region(a), region(b)}
                    or out.spec["id"] == adc.spec["id"]
                ):
                    raise DCError("OUTPUT", "放大器与 ADC 端点不匹配或断开")
                trace = {"output": out.spec, "adc": adc.spec}
            probes[index, 1] = plus
            probes[index, -1] = minus
            sources = [
                (electrode(p), s["weight"]) for p, s in zip(inlet, ch["sources"])
            ]
            ends = (electrode(a), electrode(b))
            channels.append(
                dict(
                    name=name,
                    sources=sources,
                    sink=electrode(sink),
                    shunt=ends,
                    ohm=ch["ohm"],
                    direction=ch["direction"],
                    polarity=ch["polarity"],
                    sense_plus=plus.spec,
                    sense_minus=minus.spec,
                    regions=[region(a), region(b)],
                    **trace,
                )
            )
        except DCError as exc:
            raise DCError(
                exc.code,
                name + " · " + exc.detail["message"],
                channel=name,
                cause=exc.detail,
            ) from exc
    regions = {region(e) for e in electrodes}
    if "external_return" in cfg and region(external) in regions:
        raise DCError("PORT", "域外电流平衡端与求解域相连")
    selected = [i for i in copper if i["region"] in regions]
    unused = set(board["stack"]) - {i["layer"] for i in selected}
    layers = layers_for(board, cfg, unused=unused)
    links = []
    for net in sorted({i["net"] for i in selected}):
        links.extend(barrels(board, dict(cfg, net=net), layers, selected))
    holes = {p["id"]: p for p in board["vias"] + board["pads"]}
    overrides = cfg.get("via_diameters_mm", {})
    if overrides.keys() - {x["id"] for x in links if x["kind"] == "VIA"}:
        raise DCError("VIA_SHAPE", "孔径覆盖项未对应所选区域的 VIA")
    for link in links:
        p = holes[link["id"]]
        link["net"] = p["net"]
        link["nominal_diameter_mm"] = p.get("hole_mm")
        if link["kind"] == "VIA":
            d = scalar(
                overrides.get(p["id"], p["hole_mm"] * cfg.get("hole_scale", 1)),
                "成品孔径",
            )
            if d >= p["diameter_mm"]:
                raise DCError("VIA_SHAPE", "孔径不小于过孔外径", id=p["id"])
            link["effective_diameter_mm"] = d
            t = cfg["via_plating_um"] * 0.001
            link["area_mm2"] = float(np.pi * t * (d + t))
    patches, changes = condition(selected, [*electrodes, *probes.values()], links)
    return Assembly(layers, patches, links, electrodes, probes, channels, changes)
