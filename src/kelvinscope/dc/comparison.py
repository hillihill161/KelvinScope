"""Read-only engineering change verification for differential pickup circuits."""

import csv
from copy import deepcopy
from pathlib import Path

import numpy as np

from .. import __version__
from ..api import analyze, serialize
from ..parser import check_output, loads, project_entry
from ..proof import digest
from .model import DCError
from .optimization import variants
from .recalculation import solve_version
from .revision import geometry_diff, identity, require, routes, TRACK
from .sampling import build, settings


def read(path):
    return loads(Path(path).read_text("utf-8-sig"))


def parameters(rec,cfg,mapping=None):
    require(rec.get("schema")=="kelvinscope.recommended.1" and rec.get("status")=="evaluated",
            "RECOMMENDATION","需要已完成评价的推荐文件")
    require(digest(cfg)==rec["config_digest"]==digest(rec["settings"]),"PARAMETERS","推荐文件与求解参数不一致")
    require([c["name"] for c in cfg["channels"]]==[c["channel"] for c in rec["channels"]],"PORT","推荐通道顺序不同")
    new=deepcopy(cfg)
    channels={c["name"]:c for c in new["channels"]}
    for name,ports in (mapping or {}).items():
        require(name in channels and isinstance(ports,dict) and set(ports)<={"sense_plus","sense_minus"},"PORT","只允许映射已知高阻测量端")
        for key,spec in ports.items():
            require(spec["net"]==channels[name][key]["net"],"POLARITY","测量端不可换网")
            channels[name][key]=deepcopy(spec)
    return new


def load_board(path,pcb,proof):
    data=analyze(path,pcb=pcb,pour_proof=proof)
    board=data["pcbs"][0]
    files=data["project"]["files"]
    require(not board["blocked"],"BLOCKED","板解析或连通性检查未通过",diagnostics=board["diagnostics"])
    require(not board["pour_checks"] or board.get("pour_proof"),"PROOF","含覆铜的比较必须有同版重铺凭据")
    return board,dict(path=str(project_entry(path).resolve()),files=files,input_sha256=digest(files),
                      pcb=board["uuid"],pour_proof=board.get("pour_proof"),diagnostics=board["diagnostics"])


def prepare(old,new,cfg,rec,*,before_proof=None,after_proof=None,mapping=None,pcb=None,channel=None):
    changed=parameters(rec,cfg,mapping)
    order=[c["name"] for c in cfg["channels"]]
    require(channel is None or channel in order,"CHANNEL","没有指定的通道")
    before,p=load_board(old,pcb or rec["board"]["uuid"],before_proof)
    require(p["pcb"]==rec["input"]["pcb"] and p["input_sha256"]==rec["input"]["input_sha256"]==cfg.get("input_sha256",p["input_sha256"]),
            "INPUT_CHANGED","原板与推荐所用的 PCB 或文件摘要不同")
    after,q=load_board(new,before["uuid"],after_proof)
    changed["input_sha256"]=q["input_sha256"]
    model=build(after,{k:v for k,v in changed.items() if k!="optimization"})
    allowed=[model.probes[i,sign].spec["id"] for i,c in enumerate(cfg["channels"])
             for sign,key in [(1,"sense_plus"),(-1,"sense_minus")] if key in (mapping or {}).get(c["name"],{})]
    identity(before,after,allowed)
    paths=[routes(b,c,rec) for b,c in [(before,cfg),(after,changed)]]
    for i,ch in enumerate(rec["channels"]):
        for j,side in enumerate(("sense_plus","sense_minus")):
            require(ch["ports"][side]["id"]==paths[0][i][j]["probe"]["id"],"PORT","原始探针身份不匹配")
    diff=geometry_diff(before,after)
    tracked={x["id"] for version in paths for pair in version for side in pair for x in side["tracks"]}
    unrelated= [p["id"] for edit in diff["changes"] for p in (edit["before"],edit["after"])
                if p and p["type"]!="POURED" and p["id"] not in tracked|set(allowed)]
    meta=dict(schema="kelvinscope.compare.1",version=__version__,order=order,channel=channel,
              paths=paths,inputs=[p,q],config_digest=digest(cfg),recommendation_digest=digest(rec),
              configs=[cfg,changed],mapping=mapping,unrelated=sorted(set(unrelated)),groups=[],rows=[],
              track_counts=diff["track_counts"],via_changes=diff["via_changes"])
    return (before,after),meta,diff


def metrics(e0,ep,er,noise):
    a,b,c=abs(e0),abs(ep),abs(er)
    d=a-c
    limit=max(1e-6,noise)
    return dict(original_signed_ma=e0,predicted_signed_ma=ep,recalculated_signed_ma=er,
                E0_ma=a,Ep_ma=b,Er_ma=c,predicted_gain_ma=a-b,actual_gain_ma=d,
                gap_ma=c-b,actual_gain_pct=100*d/a if a>1e-6 else None,mesh_ma=noise,
                verdict="改善" if d>limit else "恶化" if d < -limit else "原误差近零" if max(a,c)<=1e-6 else "网格波动内")


def refine(meta,step):
    if step is not None:
        meta["refine_mm"]=step
        for cfg in meta["configs"]:
            cfg["steps_mm"]=[*cfg["steps_mm"], step]
            settings({k:v for k,v in cfg.items() if k!="optimization"})


def sample(mesh,island,xy):
    """Interpolate on original triangles for attribution only, never as a post-edit reading."""
    key=str(island)
    if key+"xy" not in mesh:
        return None
    tri=mesh[key+"tri"]
    pt=mesh[key+"xy"][tri]
    keep=np.flatnonzero(((pt.min(1)-1e-9<=xy)&(xy<=pt.max(1)+1e-9)).all(1))
    for k in keep:
        w=np.linalg.solve(np.vstack((pt[k].T,np.ones(3))),[*xy,1.])
        if w.min()>=-1e-7:
            return w@mesh[key+"v"][tri[k]]
    return None


def point_response(mesh,run,locations,i,c):
    values=[]
    for side,loc in zip(("plus","minus"),locations):
        pin=run["model"]["channels"][i]["sense_"+side]
        v=sample(mesh,loc["probe"]["islands"][0],loc["xy_mm"]) if loc["layer"]==pin["layer"] else None
        if v is None:
            return None
        values.append(v)
    return (values[0]-values[1])*c["direction"]*c["polarity"]/c["ohm"]


def maxima(rows):
    out={}
    for key in ("E0_ma","Ep_ma","Er_ma"):
        x=max(rows,key=lambda r:r[key])
        out[key]=dict(ma=x[key],case=x["case"],group=x["group"],channel=x["channel"])
    return out


def evaluate(meta,rec,folders):
    configs=meta["configs"]
    groups=[]
    for cfg in configs:
        params=dict(cfg)
        search=params.pop("optimization")
        groups.append(list(variants(params,search)))
    names=meta["order"]
    labels=configs[0]["optimization"]["case_labels"]
    for g,pair in enumerate(zip(*groups,strict=True)):
        runs=[read(d/f"group-{g}.json") for d in folders]
        for r,(name,cfg),src in zip(runs,pair,meta["inputs"],strict=True):
            require(r["label"]==name and r["config_digest"]==digest(cfg)==digest(r["settings"]) and r["board"]["uuid"]==src["pcb"],
                    "PARAMETERS","复算数据与工况不匹配")
        last=[r["levels"][-1] for r in runs]
        stable=all(r["checks"]["stable"] for r in runs)
        rows=[]
        def checks(run):
            return [{k:l[k] for k in ("step_mm","nodes","cells","matrix","relative_change","barrel_change_per_a","max_kcl_per_a","power_relative_error","imbalance_per_a","max_difference_a")} for l in run["levels"]]
        group=dict(label=pair[0][0],stable=stable,levels=list(map(checks,runs)),
                   closure=[l["attribution"]["closure_ma_per_a"] for l in last],channels=[])
        with np.load(folders[0]/f"mesh-{g}.npz") as raw,np.load(folders[1]/f"mesh-{g}.npz") as revised:
            for i,(c,rc) in enumerate(zip(pair[0][1]["channels"],rec["channels"],strict=True)):
                hist=rc["baseline"][g]
                pred=rc["predicted"]["metrics"][g] if rc["predicted"] else hist
                history=runs[0]["levels"][len(rec["settings"]["steps_mm"])-1]
                require(np.allclose(hist["response"],history["matrix"][i],atol=1e-8,rtol=1e-8),"BASELINE","未复现推荐文件原矩阵",channel=c["name"],group=g)
                before,after=[v[i] for v in meta["paths"]]
                realized=[dict(q,probe=p["probe"]) for p,q in zip(before,after)]
                projected=point_response(raw,runs[0],realized,i,c)
                newpoint=point_response(revised,runs[1],after,i,c)
                info=dict(name=c["name"],matrix=[last[0]["matrix"][i],pred["response"],last[1]["matrix"][i]],
                          gain_pct=[last[0]["gain_error_pct"][i],pred["gain_error_pct"],last[1]["gain_error_pct"][i]],
                          coupling=[last[0]["coupling_ma_per_a"][i],pred["coupling_ma_per_a"],last[1]["coupling_ma_per_a"][i]])
                subset=[]
                for j,(a,b) in enumerate(zip(last[0]["cases"],last[1]["cases"],strict=True)):
                    x,y=a["readings"][i],b["readings"][i]
                    currents=a["actual_a"]
                    require(currents==b["actual_a"]==[cfg["cases_a"][j][n] for n in names],"PARAMETERS","激励顺序或数值不一致")
                    theory=pred["cases"][j]["error_ma"]
                    require(abs((np.dot(pred["response"],currents)-currents[i])*1000-theory)<1e-6,"PREDICTION","预测矩阵与明细不一致")
                    noise=sum(abs(r["levels"][-2]["cases"][j]["readings"][i]["error_ma"]-z["error_ma"]) for r,z in zip(runs,(x,y)))
                    def probe_error(v):
                        return None if v is None else float((v@currents-currents[i])*1000)
                    row=dict(group=g+1,contact=group["label"],case=j+1,label=labels[j],channel=c["name"],actual_a=currents[i],
                             original_a=x["indicated_a"],predicted_a=pred["cases"][j]["indicated_a"],recalculated_a=y["indicated_a"],
                             old_field_at_actual_ma=probe_error(projected),new_field_at_actual_ma=probe_error(newpoint),
                             stable=stable,**metrics(x["error_ma"],theory,y["error_ma"],noise))
                    if not stable:row["verdict"]="未收敛"
                    subset.append(row)
                info.update(maxima=maxima(subset),max_noise_ma=max(x["mesh_ma"] for x in subset))
                group["channels"].append(info)
                if meta["channel"] in (None,c["name"]):rows.extend(subset)
        group["maxima"]=maxima(rows)
        meta["rows"].extend(rows)
        meta["groups"].append(group)
    meta["maxima"]=maxima(meta["rows"])
    meta["stable"]=all(g["stable"] for g in meta["groups"])
    meta["review"]=sorted(set(x for pair in meta["paths"][1] for port in pair for x in port["review"]))
    if meta["unrelated"] or meta["via_changes"]:meta["review"].append("存在额外图元或跨层接触变化")
    if not meta["stable"]:meta["review"].append("网格收敛未通过")
    return meta


def save(out,meta,diff):
    for name,data in [("comparison",meta),("geometry_diff",diff),("diagnostics",{k:meta[k] for k in ("inputs","groups","review","unrelated","via_changes")})]:
        (out/(name+".json")).write_text(serialize(data),"utf8")
    for file in ("comparison.csv","prediction_vs_recalculation.csv"):
        with (out/file).open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(meta["rows"][0]))
            writer.writeheader()
            writer.writerows(meta["rows"])
    html=Path(__file__).with_name("comparison.html").read_text("utf8")
    (out/"index.html").write_text(html.replace("COMPARE_DATA",serialize([meta,diff]).replace("<","\\u003c")),"utf8")


def command(args):
    out=args.output
    for path in (args.path,args.revised):
        entry=project_entry(path)
        check_output(entry,out)
        require(entry.suffix.lower()==".eprj3","FORMAT","比较仅支持离线 .eprj3")
    require(not out.exists() or not any(out.iterdir()),"OUTPUT","请指定新的输出目录")
    out.mkdir(parents=True,exist_ok=True)
    try:
        cfg,rec=read(args.config),read(args.recommendation)
        boards,meta,diff=prepare(args.path,args.revised,cfg,rec,before_proof=args.pour_proof,after_proof=args.revised_proof,
                                 mapping=read(args.probe_map) if args.probe_map else None,pcb=args.pcb,channel=args.channel)
        refine(meta,args.refine_mm)
        folders=[out/"before",out/"after"]
        for b,c,d in zip(boards,meta["configs"],folders):
            solve_version(b,c,d,workers=args.workers)
        evaluate(meta,rec,folders)
        save(out,meta,diff)
        print((out/"index.html").resolve())
        return int(not meta["stable"])
    except (ValueError,TypeError,KeyError,IndexError) as exc:
        detail=exc.detail if isinstance(exc,DCError) else dict(code="INVALID",message=str(exc))
        (out/"diagnostics.json").write_text(serialize(detail),"utf8")
        print(detail["code"],detail["message"])
        return 2
