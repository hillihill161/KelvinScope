"""Real off-disk revisions of a small synthetic four-terminal coupon."""
import csv
import json
import shutil
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from conftest import head, record, line, fill, pad
from test_differential import config

from kelvinscope.cli import main
from kelvinscope.api import analyze
from kelvinscope.dc.comparison import metrics, parameters, prepare, read, sample
from kelvinscope.dc.model import DCError
from kelvinscope.dc.revision import geometry_diff,identity


def board(factory,x=70,extra=None):
    shape={"padType":"RECT","width":20,"height":100}
    rec=[head(), record("BOARD","BOARD",{"path":[["R",-150,600,900,900,0,0]]}),
         pad("Xs",10,0,n="X",defaultPad=shape),
         pad("Xp",130,0,n="X",defaultPad=shape),
         fill("src",[["R",0,50,140,100,0,0]],net="X"),
         pad("neg",10,400,n="R",defaultPad=shape),
         pad("out",70,400,n="R",defaultPad=shape),
         fill("ret",[["R",0,450,80,100,0,0]],net="R"),
         pad("sense",70,250,n="R")]
    if x is not None:
        rec.append(line("track","R",start=(70,250),end=(x,365)))
    if extra:
        rec.append(extra)
    return factory(rec)


@pytest.fixture
def job(factory,tmp_path):
    def make(x=70):
        entry=board(factory,x)
        src=shutil.copytree(entry.parent,tmp_path/"base")
        cfg=config()
        cfg["channels"]=cfg["channels"][:1]
        cfg["channels"][0]["sense_minus"]["pad"]="sense"
        cfg["channels"][0]["sense_plus"]["pad"]="Xp"
        cfg["cases_a"]=[{"X":v} for v in (0,5,-5)]
        cfg["steps_mm"]=[0.25,0.15,0.1]
        cfg["optimization"]={"fixed":{"X":["plus"]},"step_mm":0.32,"radius_mm":6}
        c=tmp_path/"opt.json"
        c.write_text(json.dumps(cfg),"utf8")
        out=tmp_path/"rec"
        assert main(["optimize",str(src),"--config",str(c),"-o",str(out)])==0
        return src,entry,read(out/"config.json"),read(out/"recommended.json")
    return make


def invoke(tmp_path,src,entry,*args):
    out=tmp_path/"comparison"
    opt=tmp_path/"rec"
    rc=main(["compare",str(src),str(entry),"--config",str(opt/"config.json"),"--recommendation",str(opt/"recommended.json"),"-o",str(out),*args])
    return rc,out


def test_identity_on_disk(job,tmp_path):
    src,entry,_,_=job()
    rc,out=invoke(tmp_path,src,entry)
    assert rc==0
    assert not read(out/"geometry_diff.json")["changes"]
    assert all(r["actual_gain_ma"]==0 for r in read(out/"comparison.json")["rows"])


def test_trace_edit_and_exports(job,tmp_path,factory):
    src,entry,_,_=job()
    def hashes():
        return [sha256(p.read_bytes()).hexdigest() for p in src.rglob("*") if p.is_file()]
    original=hashes()
    board(factory,25)
    rc,out=invoke(tmp_path,src,entry,"--pcb","P","--channel","X","--refine-mm","0.08")
    assert rc==0 and hashes()==original
    d=read(out/"comparison.json")
    assert d["track_counts"]=={"modified":1}
    assert d["paths"][1][0][1]["distance_mm"]>0
    assert d["rows"][1]["actual_gain_ma"]>0
    assert d["rows"][2]["recalculated_signed_ma"]==pytest.approx(-d["rows"][1]["recalculated_signed_ma"])
    assert d["rows"][0]["actual_gain_pct"] is None
    text=(out/"index.html").read_text("utf8")
    assert json.loads(text.split('id="payload">')[1].split("</script>")[0])[0]==d
    with (out/"comparison.csv").open(encoding="utf-8-sig") as f:
        for r,c in zip(d["rows"],csv.DictReader(f),strict=True):
            for k in ("E0_ma","Ep_ma","Er_ma","actual_gain_ma","gap_ma"):
                assert r[k]==float(c[k])


def test_worse_on_disk(job,factory,tmp_path):
    # Keep the starting revision inside the fixture's proven stable mesh range.
    # The comparison itself still drives the real pickup route away from its
    # low-error location and must report the resulting degradation.
    src,entry,_,_=job(25)
    board(factory,70)
    rc,out=invoke(tmp_path,src,entry)
    assert rc==0
    assert read(out/"comparison.json")["rows"][1]["verdict"]=="恶化"


@pytest.mark.parametrize("error",["broken","short","identity","params","port","proof","parallel","input"])
def test_rejection(job,factory,tmp_path,error):
    src,entry,cfg,rec=job()
    options={}
    if error=="broken":
        board(factory,None)
    if error=="short":
        board(factory,70,line("short","R",start=(70,250),end=(70,0)))
    if error=="params":
        cfg["rho_ohm_m"]*=2
    if error=="identity":
        rec["board"]["uuid"]="foreign"
    if error=="port":
        options["mapping"]={"X":{"sink":{"pad":"neg","net":"R","layer":1}}}
    if error=="proof":
        proof=tmp_path/"wrong.json"
        proof.write_text('{"checksum":"bad"}')
        options["after_proof"]=proof
    if error=="input":
        rec["input"]["input_sha256"]="f"*64
    if error=="parallel":
        board(factory,70,line("parallel","R",start=(71,251),end=(20,360)))
        _,meta,_=prepare(src,entry,cfg,rec)
        assert meta["paths"][1][0][1]["review"]
        return
    with pytest.raises(ValueError) as exc:
        prepare(src,entry,cfg,rec,**options)
    if error in ("broken","short"):
        if error=="broken":
            assert "OPEN" in str(exc.value.detail)
        else:
            # Geometric validation rejects an unlike-net copper contact before
            # the field solver runs. Check the located physical diagnostic.
            assert exc.value.detail["code"]=="BLOCKED"
            assert any(d.get("code")=="NET_CONTACT" and set(d.get("nets",[]))=={"X","R"}
                       for d in exc.value.detail["diagnostics"])


def test_changed_net_or_pad(factory):
    a=analyze(board(factory))["pcbs"][0]
    b=deepcopy(a)
    b["pads"][0]["net"]="R"
    with pytest.raises(DCError,match="PORT"):
        identity(a,b)


def test_unrouted_recommendation(job,factory):
    src,entry,cfg,rec=job()
    board(factory,None)
    with pytest.raises(DCError,match="BLOCKED"):
        prepare(src,entry,cfg,rec)


def test_contacts_are_independent(job):
    _,_,cfg,rec=job()
    cfg["optimization"]["contacts"]={"new":{}}
    with pytest.raises(DCError,match="PARAMETERS"):
        parameters(rec,cfg)


def test_mapping_cannot_swap_polarity(job):
    _,_,cfg,rec=job()
    with pytest.raises(DCError,match="POLARITY"):
        parameters(rec,cfg,{"X":{"sense_minus":{"net":"X"}}})


@pytest.mark.parametrize("a,p,r,noise,status",[(0,0,0,0,"原误差近零"),(4,1,3.9,.2,"网格波动内"),(-5,2,-3,.1,"改善"),(2,-2,-3,0,"恶化")])
def test_metrics(a,p,r,noise,status):
    v=metrics(a,p,r,noise)
    assert v["verdict"]==status and v["gap_ma"]==abs(r)-abs(p)
    assert v["actual_gain_ma"]==abs(a)-abs(r)


def test_original_triangle_only():
    mesh={"2xy":np.array([[0,0],[1,0],[0,1]]),"2tri":np.array([[0,1,2]]),"2v":np.array([[0],[2],[3]])}
    assert sample(mesh,2,[.25,.5])==pytest.approx([2])
    assert sample(mesh,2,[.9,.9]) is None
    assert sample(mesh,1,[.25,.5]) is None
