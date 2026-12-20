"""Rebuild each mesh and retain direct readings plus signed unit fields."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

import numpy as np

from ..api import serialize
from ..proof import digest
from .differential import solve_differential
from .instrumentation import to_list
from .optimization import variants
from .sampling import settings


def field_grid(field, folder, number, pitch=0.2):
    """Area-weighted display values. Never use this raster to measure a voltage."""
    layers = {}
    for p in field:
        xy = np.asarray(p["xy_mm"])
        tri = np.asarray(p["triangles"])
        corners = xy[tri]
        a, b = (corners[:, 1:] - corners[:, :1]).transpose(1,0,2)
        area = abs(a[:,0]*b[:,1]-a[:,1]*b[:,0])/2
        center = corners.mean(axis=1)
        bins, idx = np.unique(np.floor(center/pitch).astype(int),axis=0,return_inverse=True)
        weights = area/np.bincount(idx,area)[idx]
        cols = [*bins.T]
        volts = []
        for unit in p["units"]:
            if unit is None:
                volts.append(np.zeros(len(xy)))
                cols.extend([np.zeros(len(bins))]*3)
            else:
                v = np.asarray(unit["v"])
                volts.append(v)
                for z in (v[tri].mean(axis=1), *np.asarray(unit["j_a_mm2"]).T):
                    cols.append(np.bincount(idx,z*weights))
        for row in p["error_ma_per_a"]:
            for x in row:
                cols.append(np.bincount(idx,x) if x is not None else np.zeros(len(bins)))
        layers.setdefault(p["layer"],[]).extend(to_list(np.stack(cols, axis=1).round(13)))
    save_mesh(field,folder/f"mesh-{number}.npz")
    (folder/f"field-{number}.js").write_text("window.showField("+serialize({"pitch": pitch,"layers": layers})+")","utf8")


def save_mesh(field,path):
    """Save original triangles and unit potentials for independent sampling."""
    triangles={}
    for p in field:
        key=str(p["island"])
        triangles[key+"xy"]=np.asarray(p["xy_mm"])
        triangles[key+"tri"]=np.asarray(p["triangles"])
        triangles[key+"v"]=np.asarray([u["v"] if u else np.zeros(len(p["xy_mm"]))
                                       for u in p["units"]]).T
    np.savez(path,**triangles)


def solve_version(board, config, folder, *, workers=1, prediction_steps=None):
    folder = Path(folder)
    folder.mkdir(parents=True,exist_ok=False)
    cfg = dict(config)
    opt = cfg.pop("optimization")
    settings(cfg)
    (folder/"config.json").write_text(serialize(config),"utf8")

    def run(job):
        i,(label,params)=job
        start=perf_counter()
        result=solve_differential(board,params)
        field_grid(result.pop("field"),folder,i)
        if prediction_steps is not None and prediction_steps<len(params["steps_mm"]):
            original=dict(params,steps_mm=params["steps_mm"][:prediction_steps])
            reference=solve_differential(board,original)
            save_mesh(reference["field"],folder/f"prediction-mesh-{i}.npz")
        result.pop("view")
        for level in result["levels"]:
            for sol in level["cases"]+level["units"]:
                sol.pop("via")
            level.pop("barrels")
        result.update(label=label, seconds=perf_counter()-start,config_digest=digest(params))
        (folder/f"group-{i}.json").write_text(serialize(result),"utf8")
        last=result["levels"][-1]
        print(folder.name,i,label,result["status"],last["relative_change"],last["matrix"],round(result["seconds"],2),flush=True)
        return result["status"]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run,enumerate(variants(cfg,opt))))
