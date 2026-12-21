"""Read-only engineering change verification for differential pickup circuits."""

import csv
from collections import Counter
from copy import deepcopy
from pathlib import Path

import numpy as np
import shapely as sh

from .. import __version__
from ..api import analyze, serialize
from ..parser import check_output, loads, project_entry
from ..proof import digest
from ..provenance import build_source_summary, source_html
from .instrumentation import to_list
from .model import DCError
from .network import TOL
from .optimization import variants
from .pickup import domains, identify, options, validate_location
from .recalculation import solve_version
from .revision import TRACK, geometry_diff, identity, require, routes
from .sampling import build, settings


def read(path):
    return loads(Path(path).read_text("utf-8-sig"))


def parameters(rec,cfg,mapping=None):
    require(rec.get("schema")=="kelvinscope.recommended.1" and rec.get("status")=="evaluated",
            "RECOMMENDATION","需要已完成评价的推荐文件")
    require(digest(cfg)==rec["config_digest"]==digest(rec["settings"]),"PARAMETERS","推荐文件与求解参数不一致")
    require([c["name"] for c in cfg["channels"]]==[c["channel"] for c in rec["channels"]],"PORT","推荐通道顺序不同")
    for row in rec["channels"]:
        predicted = row.get("predicted")
        require("predicted" in row and (
            (predicted is None and row.get("action") == "保留原位置")
            or (isinstance(predicted, dict) and row.get("action") == "推荐试引")
        ), "PREDICTION", "推荐动作与预测内容不符", channel=row["channel"])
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
    return board,{"path": str(project_entry(path).resolve()),"files": files,"input_sha256": digest(files),
                      "pcb": board["uuid"],"pour_proof": board.get("pour_proof"),"diagnostics": board["diagnostics"]}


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
    # An unchanged high-impedance trace can still respond to current-path edits.
    # Compare routed geometry and probe identity, not the sign of the benefit.
    modified_tracks = {
        p["id"] for edit in diff["changes"] for p in (edit["before"], edit["after"])
        if p and p["type"] in TRACK
    }
    pickup_changes = {}
    for name, old_pair, new_pair in zip(order, *paths, strict=True):
        pickup_changes[name] = any(
            a["probe"]["id"] != b["probe"]["id"]
            or a["layer"] != b["layer"]
            or any(t["id"] in modified_tracks for side in (a, b) for t in side["tracks"])
            for a, b in zip(old_pair, new_pair, strict=True)
        )
    tracked={x["id"] for version in paths for pair in version for side in pair for x in side["tracks"]}
    unrelated= [p["id"] for edit in diff["changes"] for p in (edit["before"],edit["after"])
                if p and p["type"]!="POURED" and p["id"] not in tracked|set(allowed)]
    meta={"schema": "kelvinscope.compare.1","version": __version__,"order": order,"channel": channel,
              "paths": paths,"inputs": [p,q],"config_digest": digest(cfg),"recommendation_digest": digest(rec),
              "configs": [cfg,changed],"mapping": mapping,"unrelated": sorted(set(unrelated)),"groups": [],"rows": [],
              "track_counts": diff["track_counts"],"via_changes": diff["via_changes"],
              "pickup_changes": pickup_changes,
              "source_summary": build_source_summary(before, cfg)}
    return (before,after),meta,diff


def metrics(e0, ep, er, noise, *, zero_current=False):
    require(all(type(v) in (float, int) and np.isfinite(v) for v in (e0, ep, er, noise))
            and noise >= 0, "NUMERIC", "误差或网格波动数据无效")
    a,b,c=abs(e0),abs(ep),abs(er)
    d=a-c
    limit=max(1e-6,noise)
    percent = a > 1e-6 and not zero_current
    return {"original_signed_ma": e0,"predicted_signed_ma": ep,"recalculated_signed_ma": er,
                "E0_ma": a,"Ep_ma": b,"Er_ma": c,"predicted_gain_ma": a-b,"actual_gain_ma": d,
                "gap_ma": c-b, "actual_gain_pct": 100*d/a if percent else None,
                "predicted_gain_pct": 100*(a-b)/a if percent else None, "mesh_ma": noise,
                "verdict": "改善" if d>limit else "恶化" if d < -limit else "原误差近零" if max(a,c)<=1e-6 else "网格波动内"}


def refine(meta,step):
    if step is not None:
        require("adaptive_vertices" not in meta["configs"][0], "MESH_STEP",
                "局部加密已绑定起始网格。改变起始步长后请重新优化。")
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


def prediction_close(actual, expected, *, field, channel, group, case=None, side=None):
    context = {"channel": channel, "group": group, "field": field}
    if case is not None:
        context["case"] = case
    if side is not None:
        context["side"] = side
    try:
        a = np.asarray(actual, dtype=float)
        b = np.asarray(expected, dtype=float)
        equal = (
            a.shape == b.shape
            and np.isfinite(a).all()
            and np.isfinite(b).all()
            and np.allclose(a, b, rtol=1e-8, atol=1e-9)
        )
    except (TypeError, ValueError):
        equal = False
    require(equal, "PREDICTION", "推荐预测与原板场重新取样结果不一致", **context)


def prediction_basis(mesh, run, location, board, channel_index, channel, side, original, level_index, group, rules):
    """Read a proposed point from the original solved field and bind its identity."""
    context = {"channel": channel["name"], "group": group, "side": side}
    require(isinstance(location, dict), "PREDICTION", "推荐取样点缺少位置", **context)
    try:
        xy = np.asarray(location["xy_mm"], dtype=float)
    except (KeyError, TypeError, ValueError) as exc:
        raise DCError("PREDICTION", "推荐取样点坐标无效", **context) from exc
    require(xy.shape == (2,) and np.isfinite(xy).all(),
            "PREDICTION", "推荐取样点坐标无效", **context)
    island = location.get("island")
    copper = next((x for x in board["islands"] if x["id"] == island), None)
    require(copper is not None and copper["net"] == location.get("net")
            and copper["layer"] == location.get("layer"),
            "PREDICTION", "推荐点未绑定原板同层同网铜岛", **context)
    fixed, candidates, search = rules
    require(fixed == (location.get("kind") == "保留原焊盘面积均值"),
            "PREDICTION", "推荐点与该通道固定端规则不符", **context)
    if location.get("kind") == "保留原焊盘面积均值":
        pin = run["model"]["channels"][channel_index]["sense_" + side]
        original_island = original["probe"]["islands"][0]
        sources = location.get("sources", [])
        require(pin["id"] == original["probe"]["id"]
                and location.get("layer") == original["layer"]
                and island == original_island
                and np.allclose(xy, original["xy_mm"], rtol=0, atol=1e-9)
                and any(isinstance(x, dict) and x.get("id") == pin["id"] for x in sources),
                "PREDICTION", "原焊盘面积均值位置或焊盘身份被改动", **context)
        try:
            values = np.asarray([
                level["readings"][channel_index][side + "_v"]
                for level in run["levels"][level_index]["units"]
            ], dtype=float)
        except (KeyError, IndexError, TypeError) as exc:
            raise DCError("PREDICTION", "原焊盘面积均值缺少求解读数", **context) from exc
    else:
        candidate = next((d for d in candidates if d["public"]["island"] == island), None)
        require(candidate is not None, "PREDICTION", "推荐点不在对应分流端的物理区域或允许层", **context)
        checked = validate_location(candidate, search, location)
        require(checked is not None, "PREDICTION", "推荐点不满足候选区域、退让或局部引出规则", **context)
        coords, escape = checked
        prediction_close(location.get("offsets_mm"), coords[1:], field="offsets_mm", **context)
        if escape is None:
            require(location.get("escape_mm") is None, "PREDICTION", "铜面点不应带有外缘引出", **context)
        else:
            prediction_close(location.get("escape_mm"), escape, field="escape_mm", **context)
        actual_sources = {p["id"] for p in candidate["source"] if sh.dwithin(p["geometry"], sh.Point(xy), 1e-8)}
        recorded_sources = location.get("sources")
        require(isinstance(recorded_sources, list) and actual_sources
                and all(isinstance(p, dict) and p.get("id") in actual_sources for p in recorded_sources)
                and {p["id"] for p in recorded_sources} == actual_sources,
                "PREDICTION", "推荐点的原板图元出处不匹配", **context)
        values = sample(mesh, island, xy)
    require(values is not None and np.isfinite(values).all(),
            "PREDICTION", "推荐取样点不在原板有效场网格中", **context)
    unit_values = location.get("unit_v")
    require(isinstance(unit_values, list) and len(unit_values) >= group,
            "PREDICTION", "推荐点缺少对应接触组的单位场", **context)
    prediction_close(unit_values[group - 1], values, field="unit_v", **context)
    return values


def validate_prediction(metric, response, plus, minus, channel, channel_index, cases, order, group, terminals):
    """Verify redundant prediction fields against sampled original-board unit fields."""
    context = {"channel": channel["name"], "group": group}
    require(isinstance(metric, dict), "PREDICTION", "缺少接触组预测明细", **context)
    response = np.asarray(response, dtype=float)
    prediction_close(metric.get("response"), response, field="response", **context)
    prediction_close(metric.get("gain_error_pct"), 100 * (response[channel_index] - 1),
                     field="gain_error_pct", **context)
    coupling = [None if i == channel_index else float(v * 1000)
                for i, v in enumerate(response)]
    recorded_coupling = metric.get("coupling_ma_per_a")
    require(isinstance(recorded_coupling, list) and len(recorded_coupling) == len(coupling),
            "PREDICTION", "预测耦合矩阵维度不匹配", field="coupling_ma_per_a", **context)
    for i, (actual, expected) in enumerate(zip(recorded_coupling, coupling, strict=True)):
        if expected is None:
            require(actual is None, "PREDICTION", "预测自增益项格式不符",
                    field="coupling_ma_per_a", **context)
        else:
            prediction_close(actual, expected, field=f"coupling_ma_per_a[{i}]", **context)
    recorded = metric.get("cases")
    require(isinstance(recorded, list) and len(recorded) == len(cases),
            "PREDICTION", "预测工况数与配置不匹配", field="cases", **context)
    factor = channel["direction"] * channel["polarity"] / channel["ohm"]
    expected_cases = []
    for j, (item, case) in enumerate(zip(recorded, cases, strict=True), 1):
        currents = np.asarray([case[name] for name in order], dtype=float)
        actual = float(currents[channel_index])
        plus_v = float(plus @ currents)
        minus_v = float(minus @ currents)
        measured = plus_v - minus_v
        indicated = factor * measured
        error = (indicated - actual) * 1000
        expected = {
            "case": j,
            "actual_a": actual,
            "ideal_raw_v": actual / factor,
            "plus_v": plus_v,
            "minus_v": minus_v,
            "measured_v": measured,
            "indicated_a": indicated,
            "error_ma": error,
            "absolute_error_ma": abs(error),
            "relative_error_pct": error / (10 * actual) if actual else None,
            "extra_plus_ma": 1000 * factor * (plus_v - float(terminals[0] @ currents)),
            "extra_minus_ma": 1000 * factor * (float(terminals[1] @ currents) - minus_v),
        }
        expected_cases.append(expected)
        require(isinstance(item, dict) and item.get("case") == j,
                "PREDICTION", "预测工况记录顺序或格式无效", case=j, **context)
        for key, value in expected.items():
            if value is None:
                require(key in item and item[key] is None, "PREDICTION", "预测零电流相对误差必须为空",
                        field=key, case=j, **context)
            else:
                prediction_close(item.get(key), value, field=key, case=j, **context)
    peak = max(x["absolute_error_ma"] for x in expected_cases)
    zero = TOL * max(abs(v) for case in cases for v in case.values()) * 1000
    prediction_close(metric.get("worst_ma"), 0.0 if peak <= zero else peak, field="worst_ma", **context)
    worst = metric.get("worst_case")
    require(type(worst) is int and 1 <= worst <= len(cases), "PREDICTION",
            "最坏工况编号无效", field="worst_case", **context)
    prediction_close(expected_cases[worst - 1]["absolute_error_ma"], peak, field="worst_case", **context)
    return expected_cases


def maxima(rows):
    out={}
    for key in ("E0_ma","Ep_ma","Er_ma"):
        x=max(rows,key=lambda r:r[key])
        out[key]={"ma": x[key],"case": x["case"],"group": x["group"],"channel": x["channel"]}
    return out


def evaluate(meta,rec,folders,boards):
    configs=meta["configs"]
    groups=[]
    for cfg in configs:
        params=dict(cfg)
        search=params.pop("optimization")
        groups.append(list(variants(params,search)))
    names=meta["order"]
    original_cfg = dict(rec["settings"])
    search = options(boards[0], original_cfg, original_cfg.pop("optimization"))
    models = [build(boards[0], cfg) for _, cfg in variants(original_cfg, search)]
    reference_index = len(original_cfg["steps_mm"]) + len(original_cfg.get("adaptive_vertices", [])) - 1
    rules = {}
    for i, channel in enumerate(models[0].channels):
        source = rec["channels"][i]
        require(len(source["baseline"]) == len(models)
                and (source["predicted"] is None or len(source["predicted"]["metrics"]) == len(models)),
                "PREDICTION", "接触组数量与推荐数据不符", channel=channel["name"])
        for sign, side in ((1, "plus"), (-1, "minus")):
            fixed = side in search["fixed"].get(channel["name"], [])
            land, orig = identify(boards[0], models[0], i, sign)
            anchor = source["original"][0 if sign == 1 else 1]
            require(anchor["layer"] == orig["layer"] and anchor["island"] == orig["island"]
                    and anchor["probe"]["id"] == orig["probe"]["id"],
                    "PREDICTION", "原取样点身份不符", channel=channel["name"], side=side)
            prediction_close(anchor["xy_mm"], orig["xy_mm"], field="original.xy_mm",
                             channel=channel["name"], group=1, side=side)
            candidates = [] if fixed else list(domains(boards[0], models, i, sign, land, orig, search, Counter()))
            rules[i, side] = fixed, candidates, search
    labels=configs[0]["optimization"]["case_labels"]
    for g,pair in enumerate(zip(*groups,strict=True)):
        runs=[read(d/f"group-{g}.json") for d in folders]
        for r,(name,cfg),src in zip(runs,pair,meta["inputs"],strict=True):
            require(r["label"]==name and r["config_digest"]==digest(cfg)==digest(r["settings"]) and r["board"]["uuid"]==src["pcb"],
                    "PARAMETERS","复算数据与工况不匹配")
        last=[r["levels"][-1] for r in runs]
        stable=all(r["checks"]["stable"] is True for r in runs)
        rows=[]
        def checks(run):
            return [{k:l.get(k) for k in ("step_mm","vertices","adaptive_vertices","span_change","nodes","cells","matrix","relative_change","barrel_change_per_a","max_kcl_per_a","power_relative_error","imbalance_per_a","max_difference_a")} for l in run["levels"]]
        group={"label": pair[0][0],"stable": stable,"levels": list(map(checks,runs)),
                   "closure": [l["attribution"]["closure_ma_per_a"] for l in last],"channels": []}
        prediction_mesh=folders[0]/f"prediction-mesh-{g}.npz"
        old_mesh=prediction_mesh if prediction_mesh.exists() else folders[0]/f"mesh-{g}.npz"
        with np.load(old_mesh) as raw,np.load(folders[1]/f"mesh-{g}.npz") as revised:
            for i,(c,rc) in enumerate(zip(pair[0][1]["channels"],rec["channels"],strict=True)):
                hist=rc["baseline"][g]
                pred=rc["predicted"]["metrics"][g] if rc["predicted"] else hist
                history=runs[0]["levels"][reference_index]
                def voltages(key, i=i, history=history):
                    return np.array([u["readings"][i][key] for u in history["units"]])
                terminals = voltages("shunt_plus_v"), voltages("shunt_minus_v")
                baseline = validate_prediction(hist, history["matrix"][i], voltages("plus_v"),
                                               voltages("minus_v"), c, i, cfg["cases_a"], names,
                                               g+1, terminals)
                before,after=[v[i] for v in meta["paths"]]
                realized=[dict(q,probe=p["probe"]) for p,q in zip(before,after)]
                projected=point_response(raw,runs[0],realized,i,c)
                newpoint=point_response(revised,runs[1],after,i,c)
                predicted_response=np.asarray(history["matrix"][i],dtype=float)
                if rc["predicted"]:
                    chosen=rc["predicted"]
                    points=[]
                    for side,original in zip(("plus","minus"),meta["paths"][0][i],strict=True):
                        points.append(prediction_basis(raw,runs[0],chosen[side],boards[0],i,c,side,original,
                                                       reference_index,g+1,rules[i,side]))
                    predicted_response=(points[0]-points[1])*c["direction"]*c["polarity"]/c["ohm"]
                    predicted_cases=validate_prediction(pred,predicted_response,points[0],points[1],
                                                        c,i,cfg["cases_a"],names,g+1,terminals)
                else:
                    predicted_cases=baseline
                info = {
                    "name": c["name"],
                    "pickup_changed": meta["pickup_changes"][c["name"]],
                    "prediction_scope": ("baseline" if rc["predicted"] is None else
                                         "candidate" if meta["pickup_changes"][c["name"]]
                                         else "reference_only"),
                    "matrix": [last[0]["matrix"][i], to_list(predicted_response), last[1]["matrix"][i]],
                    "gain_pct": [last[0]["gain_error_pct"][i], 100 * (predicted_response[i] - 1), last[1]["gain_error_pct"][i]],
                    "coupling": [last[0]["coupling_ma_per_a"][i],
                                 [None if k == i else float(v * 1000) for k, v in enumerate(predicted_response)],
                                 last[1]["coupling_ma_per_a"][i]],
                }
                subset=[]
                for j,(a,b) in enumerate(zip(last[0]["cases"],last[1]["cases"],strict=True)):
                    x,y=a["readings"][i],b["readings"][i]
                    currents=a["actual_a"]
                    require(currents==b["actual_a"]==[cfg["cases_a"][j][n] for n in names],"PARAMETERS","激励顺序或数值不一致")
                    theory=predicted_cases[j]["error_ma"]
                    noise=sum(abs(r["levels"][-2]["cases"][j]["readings"][i]["error_ma"]-z["error_ma"]) for r,z in zip(runs,(x,y)))
                    def probe_error(v, currents=currents, i=i):
                        return None if v is None else float((v@currents-currents[i])*1000)
                    row=dict(group=g+1,contact=group["label"],case=j+1,label=labels[j],channel=c["name"],actual_a=currents[i],
                             original_a=x["indicated_a"],predicted_a=currents[i]+theory/1000,recalculated_a=y["indicated_a"],
                             old_field_at_actual_ma=probe_error(projected),new_field_at_actual_ma=probe_error(newpoint),
                             pickup_changed=info["pickup_changed"],prediction_scope=info["prediction_scope"],
                             stable=stable,**metrics(x["error_ma"], theory, y["error_ma"], noise,
                                                    zero_current=currents[i] == 0))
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
    meta["review"]=sorted({x for pair in meta["paths"][1] for port in pair for x in port["review"]})
    if meta["unrelated"] or meta["via_changes"]:meta["review"].append("存在额外图元或跨层接触变化")
    if not meta["stable"]:meta["review"].append("网格收敛未通过")
    return meta


def save(out,meta,diff):
    for name,data in [("comparison",meta),("geometry_diff",diff),("diagnostics",{k:meta[k] for k in ("inputs","groups","review","unrelated","via_changes","source_summary")})]:
        (out/(name+".json")).write_text(serialize(data),"utf8")
    (out / "source-summary.json").write_text(serialize(meta.get("source_summary", {})), "utf8")
    for file in ("comparison.csv","prediction_vs_recalculation.csv"):
        with (out/file).open("w",encoding="utf-8-sig",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(meta["rows"][0]))
            writer.writeheader()
            writer.writerows(meta["rows"])
    html=Path(__file__).with_name("comparison.html").read_text("utf8")
    page = html.replace("COMPARE_DATA", serialize([meta, diff]).replace("<", "\\u003c"))
    page = page.replace("</body>", source_html(meta.get("source_summary")) + "</body>")
    page = page.replace("</html>", source_html(meta.get("source_summary")) + "</html>") if "</body>" not in page else page
    if meta.get("revised_source_summary"):
        page = page.replace("</html>", source_html(meta["revised_source_summary"], title="改版参数来源") + "</html>")
    (out/"index.html").write_text(page, "utf8")


def command(args, *, source_state=None):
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
        # 两版使用各自实际的取样映射与追加网格。
        meta["source_summary"], meta["revised_source_summary"] = [
            build_source_summary(b, c, state=source_state)
            for b, c in zip(boards, meta["configs"], strict=True)
        ]
        folders=[out/"before",out/"after"]
        for index,(b,c,d) in enumerate(zip(boards,meta["configs"],folders,strict=True)):
            solve_version(b,c,d,workers=args.workers,
                          prediction_steps=len(rec["settings"]["steps_mm"]) if index==0 else None)
        evaluate(meta,rec,folders,boards)
        save(out,meta,diff)
        print((out/"index.html").resolve())
        return int(not meta["stable"])
    except (ValueError,TypeError,KeyError,IndexError) as exc:
        detail=exc.detail if isinstance(exc,DCError) else {"code": "INVALID","message": str(exc)}
        (out/"diagnostics.json").write_text(serialize(detail),"utf8")
        print(detail["code"],detail["message"])
        return 2
