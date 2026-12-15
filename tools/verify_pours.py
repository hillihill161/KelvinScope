"""本机可选覆铜复验。只在 CLI 隐藏会话中重铺临时完整副本。"""

import argparse
import base64
import io
import json
import math
import shutil
import tempfile
import zipfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import shapely as sh

from kelvinscope.api import _write
from kelvinscope.board import Builder, schematic_index
from kelvinscope.cam import calibrate, compare, drills, gerber
from kelvinscope.connectivity import connect
from kelvinscope.parser import project_entry, read_project
from kelvinscope.proof import METHOD, digest, proof_path, read_proof, source_fills
from tools.editor import cli


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


@contextmanager
def session(entry=None):
    busy = {s["sessionId"] for s in cli("session", "list") if s["status"] != "closed"}
    args = ["open", "--headless", "true"]
    if entry:
        args.extend(["--path", entry.as_posix()])
    sid = cli(*args)["sessionId"]
    info = next(s for s in cli("session", "list") if s["sessionId"] == sid)
    require(
        sid not in busy and info["origin"] == "cli" and info["headless"],
        "非本次 CLI 会话",
    )
    try:
        if entry:
            require(Path(info["path"]).resolve() == entry, "目标工程路径不符")
        yield sid
    finally:
        require(
            cli("session", "close", "--session", sid, "--destroy")["status"]
            == "closed",
            "关闭会话失败",
        )


def same(a, b):
    # getSourceStrictComplex 重开后会有浮点往返误差，路径拓扑及操作码必须相同。
    if isinstance(a, dict):
        return (
            isinstance(b, dict)
            and a.keys() == b.keys()
            and all(same(a[k], b[k]) for k in a)
        )
    if isinstance(a, list):
        return (
            isinstance(b, list)
            and len(a) == len(b)
            and all(same(x, y) for x, y in zip(a, b))
        )
    if type(a) in (float, int) and type(b) in (float, int):
        return math.isclose(a, b, rel_tol=0, abs_tol=1e-10)
    return type(a) is type(b) and a == b


def verify_records(expected, records, label):
    lookup = {r["parent"]: {"layer": r["layer"], "fill": r["fill"]} for r in records}
    require(
        len(lookup) == len(records) and lookup.keys() == expected.keys(),
        label + " 的父边界不一致",
    )
    changed = [k for k, v in expected.items() if not same(v, lookup[k])]
    require(
        not changed,
        label + " 与原实铜不一致，需另在工程副本重铺保存并复核 " + str(changed),
    )


def capture(source, project, doc):
    doctor = cli("doctor")
    mode = cli("mode", "query")["mode"]
    require(
        doctor["connected"]
        and doctor["versionMatch"]
        and mode in {"HALF_OFFLINE", "OFFLINE"},
        "需要连接匹配版本的本地客户端，且工程使用本地模式",
    )
    with session() as sid:
        loc = cli(
            "invoke",
            "--session",
            sid,
            "--code",
            "return {root:await eda.sys_FileSystem.getProjectsPaths(),client:eda.sys_Environment.isClient(),version:eda.sys_Environment.getEditorCurrentVersion()}",
        )
    require(
        loc["client"] and loc["version"] == doc.head["editVersion"] == "4.1.126",
        "未标定的编辑版本",
    )
    root = Path(loc["root"][0]).resolve(strict=True)
    require(not root.is_relative_to(source), "副本目录不可位于输入内")
    expected = source_fills(doc)
    require(expected, "没有可供验证的缓存")
    with tempfile.TemporaryDirectory(dir=root, prefix="ks-verify-") as td:
        copy = shutil.copytree(source, Path(td), dirs_exist_ok=True)
        entry = (
            (copy / project["entry"]).rename(copy / (copy.name + ".eprj3")).resolve()
        )
        for name, h in project["files"].items():
            file = entry if name == project["entry"] else copy / name
            require(sha256(file.read_bytes()).hexdigest() == h, "复制期间输入已改变")

        def run(rebuild):
            args = {
                "uuid": doc.id,
                "ids": list(expected),
                "path": entry.as_posix(),
                "rebuild": rebuild,
            }
            with session(entry) as sid:
                result = cli(
                    "invoke",
                    "--session",
                    sid,
                    "--timeout",
                    "120000",
                    "--args",
                    json.dumps(args),
                    "--code-file",
                    str(Path(__file__).with_suffix(".js").resolve()),
                )
                require(result["board"]["uuid"] == doc.id, "回读目标 PCB 不符")
                return result

        print("正在独立副本重铺并核对原缓存", flush=True)
        before = run(True)
        verify_records(expected, before["before"], "编辑器初读")
        verify_records(expected, before["rebuilt"], "重新铺铜")
        _, saved = read_project(entry)
        saved_fills = source_fills(saved["PCB", doc.id])
        require(saved_fills == expected, "保存后的磁盘记录与输入不一致")
        print("正在重开副本，执行 DRC 并读取制造层", flush=True)
        after = run(False)
        verify_records(expected, after["reloaded"], "重开回读")
        require(after["drc"] is True, "副本未通过编辑器 DRC")
        require(
            source_fills(read_project(entry)[1]["PCB", doc.id]) == saved_fills,
            "重开后磁盘缓存已变化",
        )
        payload = base64.b64decode(after["b64"], validate=True)
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            require(z.testzip() is None, "制造数据校验失败")
            files = {k: z.read(k) for k in z.namelist()}
    return files, {
        "client": doctor["bridgeVersion"],
        "mode": mode,
        "gerber_sha256": sha256(payload).hexdigest(),
        "rebuilt_sha256": digest(expected),
        "saved_sha256": digest(saved_fills),
        "reopened": True,
        "drc": True,
    }


def check_endpoints(board, layer, holes, rims, drill_ids, matched):
    """按岛核对每个端点。镀孔检查钻后整圈，表贴焊盘取扣孔后内部点。"""
    pads = {
        p["id"]: p["geometry"]
        for p in board["primitives"]
        if p["layer"] == layer and p["type"] == "PAD"
    }
    count = 0
    for link in board["links"]:
        for tap in link["contacts"]:
            if tap["layer"] != layer:
                continue
            rim = rims[drill_ids[link["id"]]]
            require(
                matched[tap["island"]].covers(rim),
                f"第 {layer} 层镀孔 {link['id']} 的制造层铜岛不符",
            )
            count += 1
    for pad in board["pads"]:
        if pad["plated"] or layer not in pad["layers"]:
            continue
        ids = [i for i in pad["islands"] if i in matched]
        probe = pads[pad["id"]].difference(holes).representative_point()
        require(
            len(ids) == 1 and matched[ids[0]].contains(probe),
            f"第 {layer} 层焊盘 {pad['id']} 的制造层铜岛不符",
        )
        count += 1
    return count


def compare_cam(project, docs, doc, files):
    builder = Builder(doc, project, docs, schematic_index(project, docs))
    stack = builder.stack
    names = [
        "Gerber_TopLayer.GTL",
        *[f"Gerber_InnerLayer{i}.G{i}" for i in range(1, len(stack) - 1)],
        "Gerber_BottomLayer.GBL",
    ]
    require(stack[0] == 1 and stack[-1] == 2, "不支持的叠层顺序")
    layers = {}
    texts = {}
    for layer, name in zip(stack, names):
        texts[layer] = text = files[name].decode("utf8")
        require(
            "%MOMM*%" in text and "%FSLAX45Y45*%" in text and "%LPC" not in text,
            "仅支持正片毫米 4:5",
        )
        row = layers[str(layer)] = {"sha256": sha256(files[name]).hexdigest()}
        parents = [r for r in doc.active("POUR") if r.data["layerId"] == layer]
        if parents:
            unit, row["pours"] = calibrate(parents, builder.cache, text)
            builder.verified_units.update({r.id: unit for r in parents})
    print("核对钻孔、各层铜岛和导电区域", flush=True)
    board = connect(builder.build())
    errors = [
        x["code"]
        for x in project["diagnostics"] + board["diagnostics"]
        if x["level"] == "error"
    ]
    require(not errors, f"仍有阻断项 {errors}")
    drill_shapes = []
    plated = []
    for kind in ("PTH", "NPTH"):
        key = f"Drill_{kind}_Through.DRL"
        if key in files:
            shapes = drills(files[key].decode("utf8"))
            drill_shapes.extend(shapes)
            if kind == "PTH":
                plated = shapes
    holes = sh.union_all(drill_shapes)
    require(len(drill_shapes) == len(board["cuts"]), "钻孔数量不符")
    diff = (
        compare(sh.union_all([c["geometry"] for c in board["cuts"]]), holes)
        if holes.area
        else {"xor_ratio": 0.0}
    )
    diff["count"] = len(drill_shapes)
    require(diff["xor_ratio"] < 0.001, "钻孔偏差超限")
    # 钻孔编号由制造文件独立确定。逐孔核对真实镀接层，不能只比较面积总量。
    tree = sh.STRtree(plated)
    expected = {}
    for item in board["pads"] + board["vias"]:
        if item["plated"]:
            ids = tree.query(item["drill"].centroid, predicate="within")
            require(len(ids) == 1, "镀通孔不能唯一对应独立钻孔数据")
            expected[item["id"]] = int(ids[0])
    require(
        len(expected)
        == len(set(expected.values()))
        == len(plated)
        == len(board["links"]),
        "镀通孔与跨层连接数量或位置不符",
    )
    rims = [p.boundary for p in plated]
    for layer, text in texts.items():
        original = gerber(text)
        cam = original.difference(holes)
        sh.prepare(original)
        contacts = {expected[x["id"]] for x in board["links"] if layer in x["layers"]}
        if rims:
            full = {i for i, v in enumerate(sh.covers(original, rims)) if v}
            touched = {i for i, v in enumerate(sh.intersects(original, rims)) if v}
            require(contacts == full == touched, f"第 {layer} 层的孔壁接触不符或不完整")
        islands = {
            i["id"]: i["geometry"] for i in board["islands"] if i["layer"] == layer
        }
        require(cam.area > 0 and islands, "空铜层无法验证")
        parts = sh.get_parts(cam)
        sh.prepare(parts)
        tree = sh.STRtree(parts)
        mapped = set()
        matched = {}
        for idx, island in islands.items():
            ids = tree.query(island.representative_point(), predicate="within")
            require(
                len(ids) == 1 and int(ids[0]) not in mapped, "制造层铜岛无法一一对应"
            )
            j = int(ids[0])
            require(
                island.contains(parts[j].representative_point()), "制造层铜岛反查失败"
            )
            mapped.add(j)
            matched[idx] = parts[j]
        row = layers[str(layer)]
        row["plated_contacts"] = len(contacts)
        row["endpoint_contacts"] = check_endpoints(
            board, layer, holes, rims, expected, matched
        )
        row.update(
            regions=len(islands),
            cam_regions=len(parts),
            unmatched=len(parts) - len(mapped),
            metal=compare(sh.union_all(list(islands.values())), cam),
        )
        require(
            row["unmatched"] == 0 and row["metal"]["xor_ratio"] < 0.001,
            "制造层铜岛或面积差异超限",
        )
        print(layer, len(islands), row["metal"]["xor_ratio"], flush=True)
    return {
        "drills": diff,
        "endpoints": len(board["pads"]) + len(board["vias"]),
        "layers": layers,
        "units": builder.verified_units,
        "stack": stack,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument(
        "--output", type=Path, required=True, help="新建的复验 JSON 文件"
    )
    parser.add_argument(
        "--cache", action="store_true", help="按输入摘要缓存到当前用户本机"
    )
    args = parser.parse_args()
    entry = project_entry(args.source)
    require(entry.suffix.lower() == ".eprj3", "重铺复验只支持 .eprj3 文件夹工程")
    root = entry.parent
    target = args.output.resolve()
    require(
        not target.is_relative_to(root)
        and target.suffix == ".json"
        and not target.exists(),
        "请在输入目录之外指定新的 .json 文件",
    )
    require(__debug__, "制造层解码必须启用断言")
    project, docs = read_project(args.source)
    boards = [d for d in docs.values() if d.type == "PCB"]
    require(len(boards) == 1, "本机复验工具限定单 PCB 文件夹工程")
    doc = boards[0]
    files, editor = capture(root, project, doc)
    proof = dict(
        method=METHOD,
        input_sha256=digest(project["files"]),
        pcb=doc.id,
        edit_version=doc.head["editVersion"],
        **editor,
        **compare_cam(project, docs, doc, files),
    )
    proof["checksum"] = digest(proof)
    require(
        read_project(args.source)[0]["files"] == project["files"], "复验期间工程已变化"
    )
    text = json.dumps(proof, ensure_ascii=False, allow_nan=False, indent=2)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf8", newline="\n") as f:
        f.write(text)
    read_proof(project, doc, proof["stack"], target)
    print(target)
    if args.cache:
        local = proof_path(project, doc.id)
        require(not local.resolve().is_relative_to(root), "缓存目录不能位于输入内")
        local.parent.mkdir(parents=True, exist_ok=True)
        _write(local, text)
        print(local)


if __name__ == "__main__":
    main()
