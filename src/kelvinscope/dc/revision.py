"""PCB identity, actual probe paths and per-layer copper deltas, in mm."""

from collections import Counter
from math import dist

import shapely as sh

from .instrumentation import to_list
from .model import DCError
from .pickup import identify
from .sampling import build

TRACK = {"LINE", "ARC", "POLY"}


def require(condition, code, message, **context):
    if not condition:
        raise DCError(code, message, **context)


def identity(old, new, allowed_pads=()):
    """Use persistent instance IDs. Do not equate like-named disconnected conductors."""
    for board in (old,new):
        errors=[d for d in board["diagnostics"] if d["level"]=="error"]
        require(not board["blocked"] and not errors,"BLOCKED","存在物理或解析阻断项",diagnostics=errors)
    require(old["uuid"]==new["uuid"] and old["board"]==new["board"],"IDENTITY","PCB 或关联板身份不同")
    def stack(b):
        return b["stack"],{r["id"]:r["physical"] for r in b["layers"] if r["id"] in b["stack"]}
    require(stack(old)==stack(new),"STACK","层叠不一致")
    require(old["outline"] is not None and new["outline"] is not None and old["outline"].equals(new["outline"]),"OUTLINE","板框不同或缺失")
    require(set(old["declared_nets"])==set(new["declared_nets"]),"NET","网络清单不同")
    for kind, names in [("components","ref device footprint_id value part center_mm angle layer"),
                        ("pads","ref num component net layers center_mm angle plated")]:
        def entries(b, names=names, kind=kind):
            return {r["id"]:[r.get(n) for n in names.split()] for r in b[kind]}
        a,b=entries(old),entries(new)
        changed=[k for k in a if a[k]!=b.get(k)]
        extra=set(b)-set(a)
        require(not changed and (not extra or kind=="pads" and extra<=set(allowed_pads)),
                "PORT","器件或焊盘变化，新增测量焊盘需明确映射",kind=kind,changed=changed,extra=sorted(extra))
    def lands(b):
        return {(p["id"],p["layer"]):p["geometry"] for p in b["primitives"] if p["type"]=="PAD"}
    a,b=lands(old),lands(new)
    require(all(k in b and g.equals(b[k]) for k,g in a.items()),"PORT","已有焊盘几何发生变化")


def _first(path, shape):
    pts=sh.get_coordinates(path.intersection(shape))
    if not len(pts):
        return None
    return min(to_list(pts), key=lambda p: path.project(sh.Point(p)))


def landing(board,model,row,sign,target=None):
    """Prefer entry to a land, then entry to solid copper, then a direct probe pad."""
    land, orig=identify(board,model,row,sign)
    probe=model.probes[row,sign]
    net,layer=probe.spec["net"],probe.spec["layer"]
    parts=[p for p in board["primitives"] if p["layer"]==layer and p["role"]=="copper"]
    lines=[p for p in parts if p["type"] in TRACK and p["net"]==net and p.get("centerline") is not None]
    merged=sh.line_merge(sh.MultiLineString([p["centerline"] for p in lines]))
    paths=[g for g in sh.get_parts(merged) if g.intersects(probe.geometry)]
    data={"probe": probe.spec,"layer": layer,"net": net,"xy_mm": orig["xy_mm"],"kind": orig["kind"],
              "path_mm": [],"tracks": [],"length_mm": 0,"review": [],"terminal": land.spec}
    direct=any(probe.spec["id"]==p.spec["id"] for p in model.electrodes)
    fills=[p for p in parts if p["net"]==net and p["type"] in ("FILL","POURED")]
    if len(paths)==1:
        path=paths[0]
        if sh.Point(path.coords[0]).distance(probe.geometry)>sh.Point(path.coords[-1]).distance(probe.geometry):
            path=path.reverse()
        used=[p for p in lines if path.intersection(p["centerline"]).length>0]
        metal=sh.union_all([p["geometry"] for p in used])
        cover=sh.union_all([p["geometry"] for p in fills])
        pour=_first(path,cover)
        entry=orig["route"].get("pad_entry_mm") or _first(path,land.geometry)
        early=metal.difference(land.geometry.union(probe.geometry)).intersection(cover)
        gaps=[metal.distance(i["geometry"]) for i in board["islands"] if i["layer"]==layer and i["net"]!=net]
        data.update(path_mm=list(path.coords),end_mm=list(path.coords[-1]),length_mm=path.length,
                    tracks=[{"id": p["id"],"width_mm": p["width_mm"],"source": p["source"]} for p in used],
                    pour_entry_mm=pour,pad_entry_mm=entry,extra_overlap_mm2=early.area,
                    min_other_net_mm=min(gaps,default=None))
        if entry:
            data.update(xy_mm=entry,kind="中心线入焊盘")
            if early.area>1e-9:
                data["review"].append("焊盘外另有同网实铜接触")
        elif pour:
            data.update(xy_mm=pour,kind="中心线首次进入载流铜面")
        else:
            data["review"].append("路径末端未识别到焊盘或铜面")
        if any(p not in used and metal.intersects(p["geometry"]) for p in lines):
            data["review"].append("另有同网走线相接，需排除分支")
    elif len(paths)>1:
        data["review"].append("多条走线接入测量焊盘")
    elif not direct and not any(probe.geometry.intersects(p["geometry"]) for p in fills):
        data["review"].append("无法唯一提取同层取样路径")
    if target:
        data["target_mm"]=target["xy_mm"]
        data["distance_mm"]=dist(data["xy_mm"],target["xy_mm"])
        if "end_mm" in data:
            data["end_distance_mm"]=dist(data["end_mm"],target["xy_mm"])
        if target["layer"]!=layer:
            data["review"].append("实现铜层不同")
    return data


def routes(board,config,rec):
    m=build(board,{k:v for k,v in config.items() if k!="optimization"})
    out=[]
    for i,c in enumerate(rec["channels"]):
        points=[]
        for j,key in enumerate(("plus","minus")):
            target=c["predicted"][key] if c["predicted"] else c["original"][j]
            item=landing(board,m,i,1-2*j,target)
            require(item["net"]==c["ports"]["sense_"+key]["net"],"PORT","高阻探针网络改变")
            points.append(item)
        out.append(points)
    return out


def geometry_diff(old,new):
    def records(b):
        return {(p["id"],p["layer"],p["type"]):p for p in b["primitives"] if p["role"] in ("boundary","copper")}
    def export(p):
        return {k:p[k] for k in ("id","type","layer","net","parent","width_mm","centerline","geometry","source") if k in p}
    a,b=records(old),records(new)
    changes=[]
    for key in sorted(a.keys()|b.keys()):
        x,y=a.get(key),b.get(key)
        if x and y and x["net"]==y["net"] and x["geometry"].equals(y["geometry"]):
            continue
        changes.append({"action": "modified" if x and y else "added" if y else "deleted",
                            "type": key[2],"before": export(x) if x else None, "after": export(y) if y else None})
    layers=[]
    for layer in old["stack"]:
        def copper(board, layer=layer):
            return [i for i in board["islands"] if i["layer"]==layer]
        left,right=copper(old),copper(new)
        def merged(items):
            return sh.union_all([p["geometry"] for p in items])
        def vanished(items,other):
            return [p["id"] for p in items if not any(p["net"]==q["net"] and p["geometry"].intersects(q["geometry"]) for q in other)]
        def pours(items, layer=layer):
            return merged(p for p in items.values() if p["layer"]==layer and p["type"]=="POURED")
        u,v=merged(left),merged(right)
        p,q=pours(a),pours(b)
        layers.append({"layer": layer,"before": len(left),"after": len(right),"lost": vanished(left,right),"born": vanished(right,left),
                           "copper_added_mm2": v.difference(u).area,"copper_removed_mm2": u.difference(v).area,
                           "pour_added_mm2": q.difference(p).area,"pour_removed_mm2": p.difference(q).area,
                           "pour_added": q.difference(p),"pour_removed": p.difference(q),
                           "removed": u.difference(v),"added": v.difference(u),"common": u.intersection(v)})
    def links(board):
        return {x["id"]:[x["net"],sorted(x["layers"])] for x in board["links"]}
    x,y=links(old),links(new)
    return {"bounds": old["outline"].bounds,"outline": old["outline"],"layers": layers,"changes": changes,
                "counts": [old["counts"],new["counts"]],"via_changes": [{"id": k,"before": x.get(k),"after": y.get(k)} for k in sorted(x.keys()|y.keys()) if x.get(k)!=y.get(k)],
                "track_counts": dict(Counter(c["action"] for c in changes if c["type"] in TRACK))}
